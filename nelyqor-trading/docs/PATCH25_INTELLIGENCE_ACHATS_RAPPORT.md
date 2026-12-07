# PATCH 25 — Intelligence des achats et gestion automatique du risque

Branche : `claude/patch25-risque-auto`. Rien n'est fusionné ni déployé. Le trading réel reste désactivé.
Le portefeuille de 500 € n'est pas réinitialisé et l'apprentissage existant est conservé. La branche d'audit et
d'exports de Codex n'est pas intégrée.

## 1. Résumé

| Constat | Cause établie | Correction |
|---|---|---|
| Aucun achat depuis le nouveau départ | La garde statistique (≥ 20 cycles PAR marché ET t ≥ seuil corrigé ≈ 3,9) n'est presque jamais franchie | Garde principale **inchangée** ; mode expérimental borné, désactivé par défaut, pour mesurer les signaux refusés faute d'historique |
| « historique insuffisant (< 20 cycles) » | Les stratégies produisent peu de cycles par marché (quelques-uns à quelques dizaines sur 125 jours) ; le départ n'a **pas** effacé les bougies | Mutualisation bayésienne prudente entre marchés (laboratoire + mode expérimental) |
| 26 hausses sans déclenchement | Les six stratégies décident sur des bougies d'une heure ; une hausse de quelques dizaines de minutes ne produit pas de signal horaire | Règles de détection précoce multi-horizons, **au laboratoire** (non branchées) |
| 7 « latences excessives » | Mauvaise attribution : l'attente derrière le cycle de 60 s était classée avant le vrai motif | Classement corrigé, anciennes entrées reclassées, latence mesurée par étape |
| Statistiques du journal mêlant avant/après départ | Le journal est conservé au départ (voulu) mais n'était pas daté par période | Bilans séparés « avant départ » / « depuis le départ » |
| Profils manuels | Demande du propriétaire | Remplacés par la gestion automatique du risque, migration sans perte |

## 2. Période exacte des statistiques du journal des opportunités manquées

Le journal (`opportunites_manquees_etat`) est **conservé** par le nouveau départ (Patch 24 : on ne supprime pas
l'apprentissage). Les 110 mouvements classés et leurs causes couvraient donc **toute la vie du journal**, avant et après
le départ du 7 décembre. Le journal garde les 300 dernières entrées classées ; les compteurs sont cumulés.

Correction : `resume(depart_ms)` publie désormais `periodes.avant_depart` et `periodes.depuis_depart`, en prenant la
date du départ dans `nouveau_depart.ts_ms`. Après installation, l'application affichera les deux bilans séparément.
Les chiffres exacts par période ne peuvent être lus que sur le serveur (la base de production n'est pas accessible
d'ici, et rien n'a été inventé).

## 3. Audit de la garde mathématique

Conditions cumulées avant tout achat (moteur principal, inchangées par ce patch) :

1. au moins 250 bougies horaires ;
2. un signal d'entrée de l'une des 6 stratégies sur la série glissante (rafraîchie toutes les 5 min) ;
3. au moins **20 cycles complets terminés** de CETTE stratégie sur CE marché (historique horaire de 3000 bougies, soit
   environ 125 jours) ;
4. une espérance nette positive après frais, écart et glissement ;
5. **t ≥ max(2, seuil de Bonferroni)**, avec 6 stratégies × 165 marchés = 990 hypothèses, soit un seuil ≈ 3,89
   (α = 10 %) ;
6. un dimensionnement J(f) > 0 (croissance logarithmique − λ·CVaR − γ·incertitude), un montant ≥ au minimum
   protégeable, une perte au stop ≤ budget ;
7. le comparateur acheter / acheter limite / attendre, avec la même exigence k ;
8. les invariants, le stop sous le prix vivant, les contrôles préalables et le Guardian.

**Constat chiffré** : le seuil t ≈ 3,9 sur 20 à 40 cycles exige une espérance nette de l'ordre de 0,6 à 0,9 écart-type
par position (t = μ/σ·√n). Les rendements de cycles des stratégies sur cryptomonnaies sont très dispersés : un tel
rapport n'apparaît pratiquement jamais. Les conditions 3 et 5 cumulées rendent les achats **excessivement rares par
construction**. Avec un seuil aussi élevé, la valeur k = 2 des anciens profils n'avait plus aucun effet.

**Le départ a-t-il effacé l'historique ?** Non. `depart.py` conserve les marchés et les bougies ; seuls le journal
comptable fictif et les positions repartent de 500 €. Le refus « < 20 cycles » vient du faible nombre de cycles
produits par marché, pas d'une perte de données.

**Choix retenu** : ne PAS abaisser le seuil du moteur principal (contrainte : aucun affaiblissement non justifié). Deux
voies sont étudiées et testées (§ 6) :

- **Garde bayésienne mutualisée** (`backend/portfolio/garde_bayes.py`, pur, laboratoire). Modèle normal hiérarchique :
  les espérances par marché d'une même stratégie suivent une loi commune N(μ0, τ²) estimée sur les AUTRES marchés
  (DerSimonian-Laird). Un plancher prudent τ² ≥ σ²/50 garantit que la loi commune ne vaut jamais plus de 50 cycles du
  marché. La borne basse a posteriori doit être > 0 avec z de Bonferroni sur les 6 stratégies seulement (≈ 2,13), avec
  au moins 100 cycles et 5 marchés dans la loi commune.
- **Mode expérimental** (§ 5), qui utilise la même mutualisation avec une probabilité a posteriori ≥ 80 %, pour de
  très petites positions marquées.

## 4. Les six stratégies et les 26 hausses sans déclenchement

Les stratégies (`base.py`, figé) lisent des bougies d'une heure : canaux de 48 h, moyennes 50/200, chute de 12 % pour
le rebond, etc. Depuis le patch 23, la série horaire est **glissante**, recalculée à chaque clôture de 5 min. Le signal
ne peut donc pas changer entre deux clôtures de 5 min : une réévaluation réactive plus fréquente ne crée aucun
nouveau signal. Une hausse rapide est souvent terminée avant qu'une condition horaire soit remplie, ou ne remplit
jamais ces conditions (« aucun signal »).

Étudiées au laboratoire (`backend/strategies/detection_precoce.py`, paramètres **pré-enregistrés**, aucune n'est
active) :

| Règle | Idées couvertes |
|---|---|
| `acceleration` | accélération progressive (15 min < 30 min < 1 h, normalisée par la volatilité), confirmation par le volume, cassure de la résistance des 4 h, au-dessus de la tendance longue, momentum relatif au BTC |
| `reprise_consolidation` | compression de volatilité puis sortie par le haut avec volume |
| `retournement_precoce` | sortie de survente du RSI 15 min, plus bas ascendant, pression acheteuse approchée par la position de la clôture |

Horizons 15 min, 30 min, 1 h et 4 h, construits à partir des seules bougies de 15 min clôturées. L'historique public
de Bitvavo ne fournit pas de sens des transactions sur deux ans : la « pression acheteuse » est approchée par la
position de la clôture, jamais inventée. Les horizons de 1, 5 et 10 min existent dans le moteur (21 horizons causaux,
patch 15) mais un historique de deux ans en 1 min n'est pas téléchargeable dans le budget de l'étude ; ils ne sont pas
testés ici.

Un test vérifie la causalité (valeur à t identique sur les données tronquées à t) et que ces règles ne sont pas
branchées au moteur.

## 5. Réactivité : les 7 « latences excessives »

`classer_cause` classait « latence » dès qu'un mouvement attendait plus de 1 s, **avant** de regarder le vrai résultat
(aucun signal, refus de la garde…). L'attente venait surtout du verrou de décision tenu par le cycle de 60 s, soit
1,4 à 2,2 s de `manage_positions` + `decide()`. Un mouvement arrivé pendant ce cycle attendait, puis était souvent
refusé pour une autre raison.

Corrections :

- le motif réel passe d'abord ; « latence » n'est retenu que si rien d'autre n'explique ;
- les entrées anciennes (version 1) sont reclassées au redémarrage et la cause d'origine est conservée
  (`cause_avant_patch25`) ;
- la latence est décomposée et publiée dans `reactivite.etapes_ms` (médiane, p95, p99) :
  - réception (échange → serveur),
  - file d'attente,
  - attente du cycle de décision,
  - indicateurs,
  - signal et décision,
  - contrôles préalables,
  - Guardian et exécution fictive.

Le moteur réactif fonctionne bien entre les cycles. Un test de bout en bout (mouvement de +2 % en 5 s) achète
pendant le mouvement et publie toutes les étapes.

**WebSocket au-delà de 30 marchés** : le nombre de marchés suivis est maintenant réglable par `NELYQOR_WS_MARCHES`,
borné à 100, avec un **défaut de 30 inchangé**. Chaque resynchronisation coûte un instantané REST (1 point de poids ;
limite publique 1000/min). Recommandation : essayer 60 marchés sur le serveur, après autorisation, en surveillant les
resynchronisations et la RAM. Aucun changement par défaut sans validation.

## 6. Mode expérimental (désactivé par défaut)

`backend/portfolio/experimental.py` :

- **Simulation seulement**, activé par une commande signée du propriétaire (`POST /api/control/experimental`, avec
  confirmation ; l'arrêt est libre). Audit journalisé.
- **Uniquement** pour un signal refusé par la seule garde statistique (< 20 cycles ou t sous le seuil). Une espérance
  négative sur 20 cycles ou plus, un filtre, une position existante (pas de renforcement), un stop invalide ou un
  refus du Guardian ne sont jamais contournés.
- Il faut une espérance a posteriori mutualisée positive avec une probabilité ≥ 80 %.
- **Petite position** : le minimum de Bitvavo ou le minimum protégeable par un stop, × 1 (probabilité 80 %) à × 2
  (95 % ou plus).
- Budget expérimental ≤ 10 % du capital fictif, ≤ 3 positions, perte au stop ≤ 1 % du capital.
- Même chemin d'ordre que tout achat : invariants propres, stop sous le prix vivant, baleines, contrôles, **Guardian**,
  stop posé.
- Toujours classé **après** les opportunités validées par la garde principale.
- Marquage distinct : méthode « mode expérimental (PATCH 25) », `details.experimental`, `position_meta.experimental`,
  et un journal dédié `experimental_journal_simulation`.
- Analyse après frais : `GET /api/experimental` rattache chaque position à son cycle d'achat-vente réel de la
  simulation. Il affiche « trop peu de positions pour conclure » tant que moins de 30 positions sont clôturées.
- Un seul portefeuille principal. Aucun achat n'est créé sans signal d'une stratégie active.

Coût mesuré (165 marchés synthétiques, `scripts/mesure_moteur.py`) :

| | sans mode expérimental | avec mode expérimental |
|---|---|---|
| cycle de décision | 1,34 à 1,89 s | 1,48 à 1,81 s |
| blocage max de la boucle | 0,12 s | 0,15 s |
| RAM (RSS) | 144 Mo | 144 Mo |

La mutualisation est mise à jour par lots de 5 marchés par cycle de décision ; elle est complète après environ 33 min.

## 7. Gestion automatique du risque (suppression des profils)

Les profils Prudent, Équilibré, Dynamique et Agressif ne sont plus sélectionnables. Pour CHAQUE opportunité,
`risque_auto.profil_pour` déduit la taille et la prise de risque de trois mesures :

- le score de risque (volatilité, liquidité, régime, anomalie, incertitude) ;
- la solidité statistique (t au-delà du seuil) ;
- le rendement attendu après frais.

L'enveloppe va de Prudent à Équilibré, jamais au-delà. Une opportunité plus risquée reçoit un plafond, une part de
Kelly et une perte maximale plus faibles. Un risque faible ne suffit pas : la taille n'est pleine que si l'espérance
nette atteint deux coûts aller-retour (sinon facteur de 0,25 à 1). L'exigence statistique n'est jamais abaissée. Le
mode réel garde ses paramètres d'origine.

- **Interface** : la carte « Gestion automatique du risque » remplace le sélecteur.
- **API** : `POST /api/control/profil` répond 410, et l'ancienne commande `set_profile` est refusée sans effet.
- **Migration** (`migrer_profil`, idempotente) : l'ancien choix est conservé, avec une ligne d'historique et d'audit.
  Aucune position, aucun stop et aucune protection n'est modifié.

## 8. Résultats des tests

(complété ci-dessous)

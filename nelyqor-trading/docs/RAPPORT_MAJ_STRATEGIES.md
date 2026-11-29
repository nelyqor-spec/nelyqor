# Rapport — mise à jour « Stratégies »

Branche `claude/strategies-profils`, partie de `main` = `9dcde1b`. **Rien n'est fusionné ni déployé.** Le trading réel
reste verrouillé (`NELYQOR_REAL_TRADING_ALLOWED:-false`, 2 occurrences inchangées dans `compose.yaml`).

## 1. Audit du code avant développement

| Constat | Gravité | Suite donnée |
|---|---|---|
| A1. `learning/bilan.py` : le rendement de la simulation se calculait par `dernier capital / 100 € − 1`. Un apport de capital fictif serait apparu comme un **gain**, et aurait masqué la baisse maximale. | Bloquant pour le point 4 | Corrigé : avec des apports, le rendement se rapporte au capital apporté et la baisse maximale se mesure sur un indice neutre aux apports (méthode TWR). Sans apport, le calcul reste identique (vérifié par test). |
| A2. Le simulateur papier ne connaît que le capital de départ ; il est seulement reconstruit depuis le journal au redémarrage. | Bloquant pour le point 4 | L'apport crédite aussi le simulateur (`external_deposit`), puis la reconstruction au redémarrage le reprend (test). |
| A3. L'objectif J(f) (log-croissance − CVaR − incertitude) refuse la plupart des signaux : une espérance de +5 % par trade ne suffit pas sur les données de test. | Constat, pas un défaut | C'est le comportement d'origine, et il explique une bonne part de l'inactivité du robot. Il est conservé tel quel pour Équilibré ; les profils font varier ces pénalités. L'onglet affiche désormais ce motif. |
| A4. Les raisons de refus n'existaient qu'en texte libre, par marché ; aucune vue d'ensemble « pourquoi le robot ne fait rien ». | Manque | Explication par cycle, avec refus regroupés par motif (§ 3). |
| A5. L'API calculait déjà les apports nets et le TWR de `/api/portfolio` en tenant compte des flux externes. | — | Réutilisé sans modification. |
| A6. Le moteur ne lit pas les actualités (isolation testée). | Contrainte | Conservée. Le filtre actualités est évalué par le laboratoire seulement (§ 4). |

Aucun fichier figé n'est modifié (`backend/research`, `backend/events`, `strategies/base.py`, `data/store.py`,
`data/resample.py`, `features/indicators.py`, `models/regime.py`, scripts et rapports prospectifs) : vérifié par
`git diff --name-only` et par `tests/test_gel_dependances.py`. Ces modules sont seulement **importés**.

## 2. Profils de stratégie (onglet Stratégies)

Fichier `backend/portfolio/profils.py`. Un profil ne règle **que** la sélectivité et la taille des NOUVELLES entrées
de la **simulation**.

| Paramètre | Prudent | Équilibré (= origine) | Dynamique | Agressif |
|---|---|---|---|---|
| Exigence k (borne basse = moyenne − k·erreur type) | 2,5 | 2,0 | 1,5 | 1,0 |
| Plafond de position (base) | 0,30 | 0,5 | 0,6 | 0,7 |
| Pénalité CVaR λ / incertitude γ | 0,2 / 0,75 | 0,1 / 0,5 | 0,07 / 0,35 | 0,05 / 0,25 |
| Part de Kelly | 0,15 | 0,25 | 0,35 | 0,5 |
| Perte de stress max par position | 3 % | 5 % | 6,5 % | 8 % |
| Réserve d'euros / exposition max | 30 % / 60 % | 10 % / 90 % (bornes immuables) | idem | idem |
| Refus | risque > 60/100, régime baissier | — | — | — |

Ce qui ne change jamais, quel que soit le profil :
- les sorties, les stops déjà posés et les protections chez l'échange ;
- les bornes immuables (`hard_limits.json`), puis le contrôle du Guardian ;
- l'exigence d'une espérance nette **positive** après frais, écart de prix et incertitude : aucun profil ne force de
  transaction ;
- le mode réel, qui reste sur les paramètres d'origine.

Application immédiate : la commande `set_profile` est prise par le moteur au début du cycle. Elle remet le minuteur
de décision à zéro, et la décision a donc lieu dans le même cycle. Un test vérifie qu'un cycle commençant 1 s après
le précédent décide quand même. Chaque changement est inscrit dans l'audit et dans l'historique des profils.

## 3. Comprendre le fonctionnement du robot

Le module `backend/analyse/explication.py` est publié à chaque cycle (`robot_explication`, servi par `/api/robot`).
Il contient :
- les cryptos **surveillées**, **éligibles** et **analysées**, ainsi que les motifs de non-éligibilité ;
- les **opportunités** (signal émis par une stratégie) : statut achetée ou refusée, motif, risque, gain prudent ;
- **pourquoi** : achat, vente (raison exacte, stop, invalidation, durée), positions conservées, ou inactivité
  (« aucun signal… le robot reste inactif plutôt que de forcer une transaction ») ;
- les **refus par motif** : avantage insuffisant, risque l'emporte, historique insuffisant, profil, filtre, minimum
  Bitvavo, trésorerie, bornes, données, état du robot ;
- le **risque estimé** : exposition et son niveau, risque moyen des signaux (score expérimental, pas une probabilité) ;
- les **horaires** : dernière analyse, prochaine analyse (≈ 60 s, « suspendue » si le disque est plein) et prochaine
  bougie horaire.

## 4. Intelligence et apprentissage

**Trois piliers** (`backend/analyse/piliers.py`), recalculés une fois par bougie et par crypto, et visibles en
touchant une crypto :
1. **Technique** : moyennes 50/200, MACD, RSI, ADX, Bollinger, cassure 48 h, régime.
2. **Statistique** : volatilité et son rang dans l'historique propre, z-score, autocorrélation avec seuil de
   significativité, queues épaisses, CVaR 95 %, baisse depuis le plus haut.
3. **Historique propre** : signaux passés de chaque stratégie sur cette crypto (non chevauchants, après frais) et
   transactions de la simulation sur cette crypto.

Les piliers n'interviennent **pas** dans les décisions actives.

**Filtres dérivés** (`backend/analyse/filtres.py`) : technique, statistique, historique, trois piliers réunis, et
actualités (laboratoire seulement). Leurs seuils ont été fixés à l'avance. Ils sont **causaux** : un test vérifie que
le masque à la bougie t est identique, que l'on connaisse ou non les bougies suivantes. Ils ne peuvent que **retirer**
des entrées : un autre test vérifie qu'ils n'en ajoutent jamais et ne touchent jamais une sortie.

**Activation d'un filtre** : l'API la refuse (409) si le laboratoire n'a pas validé le filtre. Une activation ne
concerne que la simulation et doit être demandée par vous ; la retirer est toujours possible.

**Laboratoire isolé** : nouveau service `laboratoire`, sans secret ni accès au moteur, aux commandes ou à
l'affichage. Il a son propre réseau ; les actualités sont montées en lecture seule. Le moteur ne lit jamais son
rapport.

Chaque jour, il :
- télécharge les bougies 1 h publiques de Bitvavo (20 marchés EUR les plus liquides, 540 jours) ;
- rejoue chaque stratégie, avec ou sans chaque filtre, sur la **dernière moitié** de l'historique (période
  d'évaluation), avec le simulateur figé : frais 0,25 %, glissement 10 pb, latence d'une bougie, stops ATR.

Critère de validation, fixé à l'avance :
- borne basse de l'IC95 (bootstrap par blocs) de la différence journalière supérieure à 0 ;
- baisse maximale pas pire de plus de 5 points ;
- résultat net positif après frais ;
- au moins 30 transactions et 90 jours.

Le filtre **actualités** est évalué au moment exact de la réception de chaque actualité négative par le robot, sans
information future. Il compare l'issue nette des entrées qu'il aurait retirées à celle des entrées conservées. Il
exige au moins 30 entrées concernées.

**Retour d'expérience** (`backend/analyse/retour.py`) : chaque transaction terminée est comparée à ce que la stratégie
annonçait lors de l'achat, avec z = (résultat − espérance) / écart-type. Les catégories sont :
- réussite, ou réussite avec chance probable ;
- **perte normale** (z ≥ −2) : l'aléa prévu par la stratégie, *pas une erreur* ;
- perte anormale, avec sa cause probable : erreur d'exécution, glissement au stop, ou hypothèse invalidée.

Les leçons sont affichées. **Aucune stratégie active n'est modifiée automatiquement.** L'apprentissage existant (en
ombre) est conservé.

## 5. Capital de simulation

`add_sim_capital` inscrit un flux « dépôt » identifié, en simulation seulement, entre 1 € et 100 000 € par apport et
1 000 000 € au total. Il crédite aussi le simulateur et force un instantané pour couper la sous-période du TWR.

Tests à l'appui :
- rien n'est effacé : exécutions, instantanés et historique restent ;
- le bénéfice de trading est inchangé par l'apport ;
- les apports nets augmentent du montant ajouté ;
- l'apport est conservé après un redémarrage.

L'API exige une confirmation explicite et un jeton CSRF.

## 6. Sécurité

- Le réel n'est pas touché : pas de profil, pas de filtre, pas d'apport côté réel (tests sur le code et en Docker).
- Les notifications sont inchangées : `notify/` n'est pas modifié et la suite existante passe.
- Les données existantes sont préservées : aucune migration de schéma, seulement de nouvelles clés `kv`, des lignes
  `external_flows` (simulation) et un nouveau volume `laboratoire_data`.
- Les nouvelles commandes passent par le canal existant : session, CSRF, prise unique par le moteur, expiration à
  10 min, audit.
- Le laboratoire est isolé par son réseau et ses montages, ce que vérifie `deploy_check.sh`.
- Le VPS n'est pas modifié.

## 7. Tests

| Suite | Résultat |
|---|---|
| pytest (local) | **849 réussis** : 820 existants et 29 nouveaux (`tests/test_maj_strategies.py`) |
| ruff, mypy (100 fichiers) | aucune erreur |
| Rendus iPhone 13 et iPhone SE, thèmes sombre et clair (mode démo) | aucun débordement, aucune erreur JavaScript |
| CI GitHub (pytest, Docker, incidents, e2e PWA) | voir le message de remise (liens) |

Ajouts aux vérifications Docker (`deploy_check.sh`) :
- laboratoire en marche, sans secret ni base du moteur ; actualités en lecture seule ; réseau isolé ;
- rapport lu par l'API ;
- explication publiée, profil Équilibré par défaut ; profil Prudent appliqué par le moteur ; profil inconnu refusé
  (422) ;
- apport de +50 € compté comme apport ; apport sans confirmation refusé (422) ;
- filtre non validé refusé (409) ;
- réel toujours verrouillé.

Le parcours iPhone (`e2e_pwa.cjs`) ajoute l'onglet Stratégies : sections présentes, changement de profil traité par
le moteur, montant invalide refusé, bouton STOP présent sur chaque onglet.

## 8. Limites et anomalies connues

1. **Aucun profil ni filtre n'est validé statistiquement.** Un profil plus offensif peut perdre davantage ; c'est
   affiché dans l'application.
2. **Les profils ne sont pas rejoués par le laboratoire** : le simulateur figé ne reproduit pas le dimensionnement du
   moteur. Leur effet se mesurera en simulation dans la durée.
3. **Le hors-échantillon est partiel** : les stratégies d'origine ont été conçues (phases 3-4) sur un historique qui
   recouvre la période d'évaluation. Seul l'effet des filtres, nouveaux et à seuils fixés a priori, y est hors
   échantillon. Les transactions postérieures à la version des paramètres (25/11/2026) sont isolées sous l'intitulé
   « prospectif ».
4. **Le filtre actualités ne peut pas être validé avant plusieurs mois** : le journal ne couvre que la période de
   collecte du service `news`, et l'application l'indique (« données insuffisantes »).
5. **Les motifs de refus sont classés à partir du texte des raisons.** Si une raison est reformulée, elle peut tomber
   en « autre motif » ; le texte exact reste affiché.
6. **Le retour d'expérience dépend des décisions conservées 90 jours.** Au-delà, la transaction est classée « référence
   indisponible ».
7. **Le premier passage du laboratoire sur le VPS** télécharge environ 200 fenêtres de bougies publiques (quelques
   minutes) et occupe jusqu'à 0,5 CPU et 900 Mo de mémoire en priorité basse, une fois par jour.
8. **Même dans le profil Agressif, le robot peut rester longtemps inactif** : l'exigence d'un gain net positif après
   frais est maintenue, et aucune transaction n'est forcée.

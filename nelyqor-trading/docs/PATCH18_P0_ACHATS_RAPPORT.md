# PATCH 18 — P0 : le robot vend mais n'achète plus

Constat du propriétaire (06/12, 21 h 37) :
- dernier achat à 14 h 41 ;
- 9 positions clôturées, dont 8 perdantes ;
- résultat réalisé : −3,98 € ;
- 13 positions ouvertes, 61,13 % du capital investi.

Le trading réel reste désactivé. Aucun seuil financier, aucune stratégie, aucune protection n'a été modifié. Aucun achat
n'est forcé. Le portefeuille n'est pas réinitialisé. Rien n'est déployé sur le VPS.

**Limite de l'enquête :** les journaux du VPS ne sont pas accessibles depuis l'environnement de développement. Les causes
ci-dessous sont des **défauts prouvés dans le code** : ils produisent exactement le symptôme observé et sont reproduits par
des tests. La section 4 indique comment confirmer sur le serveur laquelle s'est produite.

## 1. Causes trouvées (défauts du moteur)

### Défaut A — une erreur isolée annulait tout le cycle d'achat

Dans `backend/runner.py`, le cycle de décision suit cet ordre :
1. lecture des prix ;
2. relecture des bougies ;
3. gestion des positions ouvertes ;
4. décision d'achat (`decide`).

Une exception à l'étape 2 ou 3 interrompait le cycle **avant** l'étape 4. Trois cas la provoquaient :

| Cas | Code d'origine |
|---|---|
| La gestion d'**une seule** des positions échoue (réponse inattendue, donnée manquante) | `manage_positions` traitait les autres positions puis **relançait** l'erreur |
| L'analyse d'**un seul** marché échoue (donnée dégénérée) | aucune protection par marché dans `decide` : tout le cycle échouait |
| Les bougies du **seul** marché encore en retard sont illisibles (marché suspendu, retiré) | patch 17 : « si tous les marchés demandés échouent, l'erreur remonte ». Entre deux heures, la liste ne contient souvent qu'**un** marché |

Conséquences :
- les **ventes continuaient** : stops évalués à chaque lecture des prix, sorties des autres positions ;
- **aucun achat**, nulle part, sans motif de refus visible ;
- après 5 cycles en échec, le Guardian se mettait en pause (`erreurs répétées`) : achats bloqués jusqu'à une reprise
  manuelle.

Preuve : `tests/test_patch18_achats.py`. Sur le code d'origine, une erreur sur 1 position → `decide` appelé **0 fois sur 6
cycles**. Les tests échouent sur l'ancien code et passent sur le nouveau.

### Défaut B — achats refusés pour « donnée périmée » quand l'analyse est longue

Depuis le patch 16, toutes les opportunités sont d'abord analysées et classées ; les achats ne sont soumis
**qu'après** l'analyse de tous les marchés. Le Guardian refuse un achat si les prix ont plus de **15 s**.

Mesuré sur données réelles (CI, vrai Bitvavo, 434 marchés, 175 éligibles) :
- analyse et décision seules : **2,5 à 3,1 s** ;
- cycle complet avec relecture des bougies et gestion des positions : **14 à 20 s**.

L'âge des prix au moment d'un achat = temps écoulé depuis la dernière lecture des prix (jusqu'à 5 s pendant la relecture
des bougies) + gestion des 13 positions + analyse de tous les marchés. Sur la machine de la CI, cela reste sous 15 s.
Sur un serveur plus lent ou chargé, ce temps peut dépasser 15 s : **chaque achat trouvé est alors refusé** (« donnée
périmée »), alors que les ventes, qui tolèrent 120 s, continuent. C'est un **risque prouvé par le test**. Je ne peux pas
démontrer sans les journaux qu'il s'est produit sur le VPS (voir section 4).

Preuve : `test_analyse_longue_les_prix_sont_relus_avant_les_achats`. Avec une analyse de 20 s, les 2 achats étaient
refusés (« donnée périmée (20000 ms) ») ; ils sont acceptés après la correction.

## 2. Corrections

| Défaut | Correction | Ce qui ne change pas |
|---|---|---|
| A — position en échec | les autres marchés sont décidés ; **aucun achat sur le marché en échec** ; position signalée « non protégée » et notifiée | panne **générale** (toutes les positions, au moins 2) : cycle interrompu comme avant |
| A — analyse d'un marché | ce marché est refusé avec le motif « analyse impossible ce cycle » ; les autres sont décidés | — |
| A — bougies d'un marché | ce marché garde des bougies en retard : `decide` le refuse (« bougies horaires en retard ») | panne générale de Bitvavo (réseau, erreur serveur, limite de requêtes) : cycle interrompu comme avant |
| B — prix trop vieux | les prix sont **relus chez Bitvavo juste avant** de soumettre les achats classés | seuil de 15 s du Guardian inchangé ; si la relecture échoue, les achats restent refusés |

Diagnostic de l'application (Réglages → Diagnostic), nouvelles lignes :
- « Dernière décision d'achat évaluée » : en rouge au-delà de 5 min ;
- « Durée de la dernière décision » ;
- « Positions en erreur (gestion) » et « Marchés non analysés (erreur) ».

Un blocage de ce type est désormais visible immédiatement.

## 3. Vérifications

### 3.1 Simulation isolée contre le vrai Bitvavo (CI `nelyqor-achats-bitvavo`)

Moteur réel, données publiques réelles, base et portefeuille fictifs jetables. Aucune clé, aucun ordre réel.
Situation reproduite : **13 positions, 60,9 % investis** (110 € fictifs).

| Contrôle | Résultat |
|---|---|
| Décision d'achat exécutée | **6 cycles sur 6**, aucune erreur, Guardian en simulation |
| Marchés analysés / éligibles | 434 / 170 à 175 |
| Signaux d'entrée des stratégies | 23 à 26 par cycle |
| Capital disponible pour acheter | 31,94 € (trésorerie 42,92 € moins la réserve de 10 %) : **non bloquant** |
| Achats proposés par les stratégies | **0** : voir motifs ci-dessous |
| Durée de la décision seule | 2,5 à 3,1 s |
| Achat puis vente de test (15 €) | 2 exécutions (LINK-EUR, TAO-EUR) : achat accepté, protection posée, vente exécutée |
| Historique affiché vs journal comptable | écart ≤ 0,00005 € (−0,0786 / −0,078641 € ; −0,0800 / −0,079957 €) |

Motifs de non-achat sur le marché réel du 06/12 :
- 252 marchés trop peu liquides, 26 à 31 écarts de prix trop larges (inéligibles) ;
- 99 à 140 « aucun signal d'entrée » ;
- 17 à 19 « espérance nette du cycle complet négative après frais » ;
- 3 à 4 « avantage net non démontré » (seuil corrigé des tests multiples) ;
- 3 « moins de 20 cycles passés ».

Même résultat avec les **4 profils**, y compris Agressif (171 marchés évalués chacun) : aucun achat proposé.

**Lecture :** dans le marché actuel, même sans aucun défaut, le robot achète très peu. D'après les données Bitvavo du
06/12, BTC a perdu environ 21 % sur 7 jours et 36 % sur 30 jours. Les stratégies estiment une espérance négative après
frais sur la plupart des signaux. Refuser ces achats est le comportement prévu, pas un blocage. Les 8 clôtures
perdantes sur 9 sont cohérentes avec des stops touchés dans une baisse générale.

### 3.2 Tests automatiques

`tests/test_patch18_achats.py` :
1. une position en erreur → la décision continue, achat ailleurs, aucun achat sur ce marché, erreur publiée ;
2. panne générale des positions → comportement prudent inchangé ;
3. analyse d'un marché en échec → les autres marchés sont décidés ;
4. bougies du seul marché en retard illisibles → la décision continue ;
5. cycle complet achat → protection → vente → historique, résultat net exact au centime ;
6. analyse plus longue que 15 s → prix relus, achats acceptés ;
7. relecture des prix en échec → aucun achat sur données périmées ;
8. distinction panne générale / erreur propre à un marché.

Suite complète : 1 469 tests réussis (1 ignoré, 1 échec attendu).

### 3.3 Points vérifiés sans défaut

| Point demandé | Constat |
|---|---|
| Disponibilité du capital | 61 % investis : exposition maximale 90 %, réserve 10 % → environ 29 % encore utilisables. **Exception : profil Prudent**, exposition plafonnée à 60 % → au-delà, tout achat est refusé (règle du profil, voulue) |
| Restrictions de rachat | renouvellement exigé après un achat par la même stratégie (patch 15) : marché par marché, jamais global |
| Ordres d'achat simultanés | 3 au plus, mais les achats au marché sont remplis aussitôt : non bloquant |
| Réception des données Bitvavo | carnets, bougies et historique long chargés pour 175 marchés éligibles |
| Transmission des signaux | signaux → propositions → classement → Guardian → exécution : chaîne vérifiée (test 5 et CI) |
| Historique affiché | identique au journal comptable (coût moyen, frais compris) |

## 4. Confirmer la cause sur le serveur (lecture seule)

Dans l'application, **Réglages → Diagnostic** :
- version **actuelle** (patch 17) :
  - « Dernière erreur » avec une date récente et un type qui se répète → **défaut A** ;
  - « Moteur principal : en pause » ou « erreurs répétées » → défaut A, pause après 5 échecs. La reprise se fait par le
    bouton « Reprendre », après avoir lu le motif.
- **Stratégies → raisons des refus** : des refus « donnée périmée » sur des achats → **défaut B**.
- Seulement « espérance négative », « aucun signal », « avantage non démontré » → **marché défavorable**, refus voulus.
- Après installation de cette version : la ligne « Dernière décision d'achat évaluée » doit rester sous 2 min.

## 5. Fichiers

- `backend/runner.py` : erreurs isolées, relecture des prix avant les achats, durée de décision.
- `backend/api/app.py`, `frontend/app.js` : nouvelles lignes du diagnostic.
- `tests/test_patch18_achats.py` : 8 tests.
- `scripts/verifier_achats_bitvavo.py`, `.github/workflows/nelyqor-achats-bitvavo.yml` : simulation isolée contre le
  vrai Bitvavo.

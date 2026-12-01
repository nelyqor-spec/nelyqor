# PATCH 15 — Audit du robot actuel (étape 15a)

Deux volets, volontairement séparés :

1. **Audit du code** (ce document) : ce que le robot fait réellement, mesuré dans le code. Les hypothèses sont formulées
   pour être vérifiées par les données, pas présentées comme des conclusions.
2. **Audit chiffré** : `scripts/analyse_audit.py` sur l'export des données réelles du serveur
   (`scripts/export_audit.py`). Il distingue les **exécutions** (ordres remplis) des **investissements clôturés**
   (positions regroupées). Le bilan communiqué (98 transactions, 23 gagnantes, 75 perdantes) sera recalculé dans les deux
   sens. **En attente du fichier d'export.**

## 1. Chaîne de décision réelle du portefeuille principal

| Élément | Constat dans le code |
|---|---|
| Données de décision | bougies **1 h clôturées** (`INTERVAL = "1h"`), au moins 250 bougies par marché |
| Fréquence | `decide()` est appelé **chaque minute**, sur les mêmes bougies horaires pendant toute l'heure |
| Stratégies actives | momentum, breakout, mean_reversion, trend_following, swing, rebound (`config/strategies.json`, « paramètres candidats NON validés ») ; l'événementielle, l'anticipation et les sorties dynamiques sont en **observation** (aucun ordre) |
| Filtre d'entrée | espérance nette estimée à partir des signaux passés **du même marché**, sur une détention fixe de 24 bougies, coûts déduits ; au moins 20 signaux indépendants |
| Profil par défaut | « Équilibré » : entrée **à taille réduite** dès un t de Student ≥ 1,0 (au lieu de 2,0) |
| Sorties | stop à 2,5 ATR (1 h), « invalidation de la thèse » (signal de sortie de la stratégie) dès 3 bougies, durée maximale, réallocation vers une meilleure opportunité |
| Coûts | 0,25 % par ordre (taker) + écart + glissement simulé 10 pb, soit environ 0,6 à 0,8 % par aller-retour |

## 2. Causes probables des pertes (à confirmer par les données)

- **H1 — Tests multiples (cause la plus probable).** Chaque minute, environ 6 stratégies sont testées sur des dizaines de
  marchés. Avec un seuil t ≥ 1,0, une règle **sans aucun avantage** passe le filtre environ une fois sur six. Le filtre
  laisse donc passer beaucoup de signaux dus au hasard, puis les frais transforment ce hasard en pertes.
- **H2 — L'estimation ne décrit pas la politique réellement suivie.** L'espérance est calculée pour une détention fixe
  de 24 h. En direct, la position sort plus tôt : stop ATR, invalidation, réallocation. Le gain annoncé n'est donc pas
  celui de la stratégie exécutée. Cela explique en partie l'écart entre les études et la simulation.
- **H3 — Absence de délai d'attente après une sortie en direct.** Le moteur de test historique applique
  `min_hold_bars = 3` et `cooldown_bars = 6` (`backend/research/backtest.py`). La décision en direct n'a **aucun délai
  d'attente** : un signal d'entrée encore vrai pendant l'heure peut faire racheter un marché quelques minutes après sa
  vente. Ce sont les cycles achat → vente → achat qui consomment des frais. C'est aussi une divergence directe entre
  le test historique et la simulation.
- **H4 — Achats tardifs.** Momentum et breakout entrent **après** un mouvement (rendement relatif sur 24 h > 1 écart
  type, cassure du canal), là où une partie du potentiel est déjà consommée.
- **H5 — Frais dominants.** Avec des positions de quelques dizaines d'euros et un aller-retour d'environ 0,7 %, un
  mouvement favorable de moins de 0,7 % termine en perte. Le rapport chiffré compte les perdants qui auraient été
  gagnants sans frais.
- **H6 — Stops ATR sur une heure.** En marché latéral volatil, 2,5 ATR peut être touché par du bruit ordinaire.

## 3. Pourquoi les portefeuilles adaptatifs n'ont rien acheté

Dans le code, l'achat virtuel exige, pour la configuration et le régime observés :

- au moins 300 minutes d'historique **à la seconde** sur le marché ;
- au moins `N_MIN_APPRENTISSAGE` résultats passés ;
- une borne basse **positive** de l'espérance nette après frais, écart et glissement : moyenne − 1 erreur type > 0.

Pour des mouvements d'une minute, le coût d'un aller-retour (0,5 % de frais, plus l'écart et le glissement) dépasse
généralement le mouvement typique. L'espérance apprise reste donc négative et le portefeuille reste en euros. **C'est
le comportement prévu : la règle refuse d'acheter quand elle perd en moyenne.** Le rapport chiffré indiquera, par
configuration, le nombre de résultats appris et leur moyenne nette.

## 4. Décisions déjà appliquées dans l'étape 15a

- **Portefeuilles adaptatifs arrêtés** (`ADAPTATIFS_ACTIFS = False`) :
  - archive unique : état, journal, positions virtuelles figées, valeurs, apprentissage ;
  - le code est conservé et reproductible ;
  - le portefeuille principal, ses transactions, ses frais et son apprentissage sont intacts ;
  - aucun euro virtuel n'est transféré au portefeuille principal.
- **Interface** : portefeuille principal seul. Les adaptatifs sont consultables dans « Archives », historique compris.
- **Graphiques** :
  - même précision en 1 H et en 24 H quand les données disponibles sont identiques (résolution adaptée à la durée
    réelle) ;
  - graduations de prix jamais identiques (précision égale au pas) ;
  - fiches détaillées sans texte écrasé.
- **Aucune stratégie de trading n'est modifiée à ce stade.** H1 à H6 seront traitées dans l'étape 15c, après mesure,
  avec validation en laboratoire sur des données chronologiquement séparées, frais compris.

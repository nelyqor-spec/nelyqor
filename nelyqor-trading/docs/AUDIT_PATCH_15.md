# PATCH 15 — Audit, refonte et résultats (15a, 15b, 15c)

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
- À l'étape 15a, aucune stratégie n'était modifiée. H1 à H6 sont traitées ci-dessous (section 5).

## 5. Ce qui est ÉTABLI et ce qui reste une HYPOTHÈSE

| Constat | Statut | Preuve |
|---|---|---|
| Les 6 stratégies d'origine ont une espérance NETTE négative sur cycle complet (≈ −0,6 % à −1,0 % par position) | **établi** (données historiques Bitvavo, 10 marchés) | `docs/RESULTATS_ETUDE_PATCH_15.md` |
| H1 tests multiples : un seuil t ≥ 1 laisse passer du hasard | **établi** (mécanisme) ; les stratégies long terme atteignent t ≈ 2,2–2,3 en construction puis échouent sur la période finale | idem |
| H2 estimation à détention fixe ≠ politique exécutée | **établi** dans le code ; **corrigé** (`cycle.simuler`) | `tests/test_patch15_cycle.py` |
| H3 rachats immédiats après vente | **établi** dans le code ; **corrigé** (renouvellement de configuration) | idem |
| H5 frais dominants (≈ 0,8 % par aller-retour simulé) | **établi** : les stratégies court terme perdent ≈ le coût aller-retour | étude |
| H4 achats tardifs, H6 stops sur du bruit | hypothèses non isolées séparément | — |
| Pertes RÉELLES du serveur (98 transactions annoncées) | **non établi** : export non reçu | section 8 |

## 6. Corrections appliquées (PATCH 15)

- **Comptabilité** : l'historique utilise le coût moyen courant du journal comptable ; un achat ultérieur ne modifie
  jamais le coût des quantités déjà vendues. Réconciliation testée (cas imposé + 25 essais aléatoires) : quantités,
  coût restant, réalisé, latent, frais, espèces, capital.
- **Évaluation sur cycle complet** (`backend/strategies/cycle.py`) : entrée à l'ouverture suivante, stop ATR fixé à
  l'entrée (gap pris au pire), invalidation, durée maximale, frais + écart + glissement à chaque ordre, renouvellement.
  Moteur et laboratoire utilisent la MÊME fonction.
- **Seuil statistique** corrigé de Bonferroni pour toutes les hypothèses examinées à chaque décision. Le profil ne
  règle plus que la taille et le risque : plus aucun achat « en taille réduite » d'une stratégie sans avantage
  démontré, même en profil Agressif.
- **Conséquence attendue** : vu les résultats ci-dessus, le moteur de simulation n'achètera pratiquement plus rien.
  C'est la conclusion honnête : il n'existe pas aujourd'hui d'avantage démontré ; rester en euros est préférable.
- **Thèse** enregistrée avant chaque achat (objectif, fourchette 10–90 %, durée, invalidation, frais) et comparée au
  résultat après clôture ; bilan de calibration informatif, jamais de modification automatique de stratégie.
- **Archivage des adaptatifs** vérifié par relecture ; en cas d'échec : originaux conservés, alerte, nouvelle tentative.
- **Export d'audit** : liste blanche de tables, champs et clés ; JSON imbriqué nettoyé ; instantané en lecture seule.

## 7. Nouvelle architecture (préparée, en OBSERVATION)

- `backend/strategies/horizons.py` : 3 horizons à règles propres — court (15 min : cassure + volume, rebond support,
  hausse soutenue par le volume), moyen (1 h : reprise après correction, continuation, retour à la moyenne en range),
  long (1 j : cassure 55 j, accumulation, retournement confirmé). `STRATEGIES_AUTORISEES` est VIDE.
- `backend/portfolio/chaine.py` : chaîne de décision en 12 étapes (qualité des données → surveillance), qui peut
  conclure « aucun investissement » à chaque étape.
- `backend/portfolio/positions_horizon.py` : 2 positions max par crypto, horizons différents, identité persistante,
  pas de double vente (un seul solde Bitvavo par crypto), migration sans horizon inventé, risque de portefeuille sur
  les plafonds existants du propriétaire.
- Ces modules ne sont PAS branchés sur le moteur : aucune stratégie n'a passé la validation (section 5).
- **Plateforme graphique (15b)** : service `graphiques` isolé (réseau et volume propres, aucun secret, aucun accès au
  moteur) ; historiques depuis la première cotation (1 j, 4 h, 1 h ; 15 min sur 180 jours) ; chaque crypto de
  « Marchés » ouvre un graphique (chandeliers, volumes, MM 20/50/200, RSI, supports/résistances, zoom, plein écran,
  historique plus ancien). Retard des données signalé ; bougie en formation jamais affichée comme clôturée.

## 8. Audit des transactions réelles du serveur — procédure (reste à faire)

Sur le serveur, dans le dossier du robot (utiliser la version à jour du script, format `nelyqor-audit-2`) :

```
docker compose exec -T engine python - < scripts/export_audit.py > ~/nelyqor_audit.json.gz
```

Puis envoyer `nelyqor_audit.json.gz`. Il ne contient ni clé, ni mot de passe, ni signature, ni identifiant d'ordre
de l'échange (liste blanche testée). Analyse : `python scripts/analyse_audit.py nelyqor_audit.json.gz --mode simulation`.

## 9. Activation

Rien n'est activé ni déployé automatiquement. Activer une stratégie exige : verdict « avantage ROBUSTE » sur la
période finale réservée, robustesse en exécution dégradée, puis l'autorisation explicite du propriétaire.

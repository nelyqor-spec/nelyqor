# PATCH 23 — Refonte de la fréquence d'analyse, réactivité en temps réel et détection active des opportunités

Branche : `claude/patch23-multi-horizons` (créée depuis `claude/new-session-cv44ga`). **Rien n'est fusionné ni déployé.**
Trading réel désactivé, aucun ordre réel, aucun déploiement sur le VPS, aucune réinitialisation, aucune donnée supprimée.

> **Règle de lecture.** Les chiffres « données réelles » proviennent de bougies et de transactions publiques Bitvavo
> téléchargées par GitHub Actions (le conteneur de développement n'a pas accès à l'API). Les chiffres « synthétiques »
> mesurent uniquement la **mécanique** du moteur et ne sont **jamais** une preuve de rentabilité. Aucun résultat
> ci-dessous ne promet un gain futur.

---

## 1. Ce qui existait (audit avant modification)

| Élément | État avant le patch |
|---|---|
| Fréquence de décision | Cycle toutes les 5 s, mais signaux calculés sur **bougies 1 h clôturées** uniquement |
| Flux WebSocket | Branché (prix, carnet, transactions), utilisé pour la fraîcheur et l'affichage, **pas** pour décider |
| Stratégies actives | momentum, breakout, mean_reversion, trend_following, swing, rebound (+ 8 stratégies « pro » au laboratoire, désactivées) |
| Sorties | stop 2,5 ATR, suiveur après activation, sécurisation entrée + frais (Patch 19) |
| Cartes par stratégie, marqueurs sur les courbes | absents |
| Monte-Carlo | absent |
| Journal des opportunités manquées | absent (seul le suivi des signaux refusés existait) |

## 2. Cause des achats synchronisés sur les heures rondes

Toutes les stratégies lisaient la dernière bougie horaire **clôturée**. Son contenu ne change qu'à HH:00 : les signaux
de tous les marchés basculaient donc ensemble à l'heure ronde, et un mouvement survenu à HH:05 n'était vu qu'à
(HH+1):00. Démontré par le banc de scénarios (§ 7) : avec l'ancien moteur, **tous** les achats ont lieu à la seconde
3600 (11:00:00), quel que soit le moment du mouvement.

## 3. Fréquence avant / après

| | Avant | Après |
|---|---|---|
| Données d'entrée | REST + WebSocket (affichage) | WebSocket (transactions, carnet) + REST en secours |
| Surveillance des positions | boucle 5 s | **réévaluation à chaque événement, au moins chaque seconde**, priorité aux positions détenues |
| Recalcul des signaux | à l'heure ronde (bougie 1 h clôturée) | série horaire **glissante** recalculée à chaque bougie 5 min clôturée ; réévaluation immédiate sur mouvement significatif avec la bougie **en formation** clairement marquée (`serie = formation`, `cloturee: false`) |
| Horizons | 1 h | 1, 5, 10, 15, 30 min et 1 h (clôturées et en formation séparées) |
| Quotas d'achat | — | aucun ; chaque marché est évalué indépendamment |

Retour à l'ancien comportement sans redéploiement de code : ajouter `NELYQOR_CADENCE_DECISION=horaire` et
`NELYQOR_REACTIVITE=arret` dans `.env`, puis `sudo docker compose up -d engine` (variables transmises au moteur par
`compose.yaml`).

## 4. Modifications (résumé technique)

- `backend/market_data/glissantes.py` : séries horaires glissantes à partir des bougies 5 min clôturées ; horizons.
- `backend/analyse/reactif.py` : détecteur d'événements (variation 10 s / 60 s, seuil relatif à la volatilité du
  marché **et** plancher absolu supérieur aux frais aller-retour), anti-enchaînement (10 min), mesures p50/p95/p99.
- `backend/runner.py` : verrou commun cycle normal / réévaluations ; `traiter_reactif` (positions d'abord, budget de
  calcul par seconde) ; série en formation ; journal des décisions réactives ; **nouveau garde-fou
  `stop_sous_le_marche`** (§ 9) ; branchement du journal des opportunités manquées.
- `backend/strategies/opportunites.py` : stratégies `retournement` et `creux_reprise` (**laboratoire, désactivées**).
- `backend/strategies/cycle.py` : sorties de laboratoire `suiveur_volatilite`, `essoufflement`,
  `essoufflement_suiveur` ; la règle `standard` est inchangée (testé).
- `backend/analyse/montecarlo.py` + `GET /api/montecarlo/{marché}` : simulation **informative**.
- `backend/api/activite.py` + `GET /api/strategies/activite`, `/api/strategies/apprentissage`, `/api/marqueurs/{marché}`,
  `/api/opportunites_manquees` : lecture seule du journal réel.
- `backend/analyse/manquees.py` : journal des opportunités manquées.
- PWA (`app.js`, `courbe.js`, `app.css`, `demo.js`, cache `20261210-24`) : cartes par stratégie, marqueurs vert/rouge
  sur les courbes (prix, heure, résultat, stratégie), carte Monte-Carlo dans l'onglet Analyse, journal des manquées,
  apprentissage. Un seul portefeuille principal.
- Études : `scripts/etude_cadence.py`, `etude_reactivite.py`, `etude_opportunites.py`, `etude_montecarlo.py`,
  `scenarios_patch23.py` + workflows GitHub Actions correspondants.

## 5. Comparaison des cadences sur données réelles (bougies 1 min Bitvavo)

Règle d'entrée identique, coûts inclus, découpage chronologique choix / jugement (aucune donnée future).

| Cadence | Moyenne par transaction (jugement) |
|---|---|
| horaire | −1,704 % |
| 15 min | −1,747 % |
| 5 min | −1,647 % |
| 1 min | −1,568 % |

Toutes les variantes **protégées par la garde statistique** ont accepté **0 transaction** : aucune cadence ne rend
rentable une règle qui ne l'est pas. Le gain de la refonte est la **réactivité** (moment de la décision), pas un
avantage statistique démontré.

## 6. Réactivité : événementiel contre 1 s / 5 s / 15 s / 60 s — transactions publiques réelles

8 marchés (BTC, ETH, SOL, XRP, ADA, DOGE, LINK, AVAX), 1,9 million de transactions réelles, fenêtre de 7 jours
**partiellement couverte** (pagination limitée). Règle **pré-enregistrée** volontairement naïve : achat sur détection
« hausse », latence 250 ms, glissement 0,1 % + demi-écart 0,05 %, frais 0,25 % par côté ; sorties stop −1 %,
détection « baisse » ou 5 min.

| Configuration | Déclenchements | Mouvements rapides détectés (≤ 10 s) | Transactions | Net total | Net (période de jugement) | CPU |
|---|---|---|---|---|---|---|
| événementiel | 21 392 | **115 / 154** | 2 315 | −18,22 | −9,78 | 92 s |
| 1 s | 54 705 | 103 / 154 | 2 211 | −17,41 | −9,51 | 211 s |
| 5 s | 10 966 | 92 / 154 | 1 956 | −15,22 | −8,28 | 45 s |
| 15 s | 3 627 | 60 / 154 | 1 220 | −9,27 | −5,05 | 18 s |
| 60 s | 827 | 22 / 154 | 375 | −2,68 | −1,51 | 7 s |

(Net en unités de mise : somme des rendements par transaction.) Délai de la scrutation 1 s par rapport à
l'événementiel : médiane 0,58 s, p95 6,7 s ; 5 s : médiane 2,6 s, p95 28 s.

**Conclusion honnête :** l'événementiel détecte le plus de mouvements rapides et coûte moins de CPU que la
scrutation à 1 s (48,7 µs contre 111 µs par transaction). Mais **acheter sur la seule détection est perdant** :
≈ −0,79 % par transaction (≈ le coût aller-retour), 96 % de faux signaux. Dans le moteur, la détection ne fait donc
que **déclencher une réévaluation immédiate** par les stratégies et la garde statistique existantes ; elle n'achète
jamais seule. Les latences réseau et d'ordre sont mesurées séparément (`lat_ordre_ms`, délai échange → réception).

## 7. Les 10 scénarios obligatoires — ancien moteur contre nouveau (SYNTHÉTIQUE)

Moteur **complet** (Engine, Guardian, exécution simulée, stops), mêmes chemins de prix à la seconde, même sonde
d'entrée pré-enregistrée (cassure du plus haut de 24 bougies + 0,2 %, ou rebond de 3 % après chute de 6 %, 10 €,
stop 3 %). La sonde remplace la garde statistique, qui ne passerait jamais sur des données synthétiques : **seule la
mécanique est mesurée.** Reproductible : `TZ=UTC NELYQOR_ROLE=lab python scripts/scenarios_patch23.py`.

| Scénario | Moteur | Achats | Ventes | Doublons | Renforts | Opport. manquées | Délai détection (s) | Net (€) | Perte max (€) | Faux signaux | Ventes prématurées | Latence p50/p95/p99 (ms) | CPU (s) | RSS (Mo) | Erreurs |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| chute_puis_rebond | ancien | 1 | 0 | 0 | 0 | 1/1 | — | -0.023 | 0.028 | 0 | 0 | — / — / — | 2.5 | 197.3 | 0 |
| chute_puis_rebond | nouveau | 3 | 0 | 0 | 2 | 0/1 | 560 | +0.814 | 0.011 | 0 | 0 | 1.08 / 4.13 / 5.30 | 40.62 | 197.4 | 0 |
| fausse_reprise_puis_chute | ancien | 0 | 0 | 0 | 0 | 0/0 | — | +0.000 | 0.000 | 0 | 0 | — / — / — | 2.06 | 197.5 | 0 |
| fausse_reprise_puis_chute | nouveau | 1 | 1 | 0 | 0 | 0/0 | — | -0.347 | 0.347 | 1 | 0 | 2.03 / 4.85 / 5.63 | 44.6 | 197.7 | 0 |
| hausse_rapide_quelques_secondes | ancien | 1 | 0 | 0 | 0 | 1/1 | — | -0.023 | 0.028 | 0 | 0 | — / — / — | 2.65 | 197.5 | 0 |
| hausse_rapide_quelques_secondes | nouveau | 3 | 0 | 0 | 2 | 0/1 | 3 | +0.133 | 0.064 | 0 | 0 | 1.17 / 4.58 / 5.86 | 42.94 | 197.6 | 0 |
| cassure_de_resistance | ancien | 1 | 0 | 0 | 0 | 1/1 | — | -0.068 | 0.094 | 0 | 0 | — / — / — | 2.43 | 197.4 | 0 |
| cassure_de_resistance | nouveau | 3 | 0 | 0 | 2 | 0/1 | 100 | +0.261 | 0.248 | 0 | 0 | 1.18 / 5.16 / 7.07 | 41.24 | 197.6 | 0 |
| longue_tendance_haussiere | ancien | 3 | 0 | 0 | 2 | 1/1 | — | +0.703 | 0.026 | 0 | 0 | — / — / — | 2.63 | 197.4 | 0 |
| longue_tendance_haussiere | nouveau | 3 | 0 | 0 | 2 | 0/1 | 571 | +2.221 | 0.021 | 0 | 0 | 1.15 / 4.67 / 5.77 | 37.8 | 197.5 | 0 |
| retournement_baissier_brutal | ancien | 0 | 0 | 0 | 0 | 1/1 | — | +0.000 | 0.000 | 0 | 0 | — / — / — | 1.9 | 197.6 | 0 |
| retournement_baissier_brutal | nouveau | 3 | 1 | 0 | 2 | 0/1 | 139 | -1.341 | 1.920 | 1 | 0 | 2.25 / 5.80 / 7.06 | 39.92 | 197.6 | 0 |
| opportunites_a_des_heures_differentes | ancien | 3 | 0 | 0 | 0 | 2/3 | 480 | -0.070 | 0.083 | 0 | 0 | — / — / — | 3.49 | 218.6 | 0 |
| opportunites_a_des_heures_differentes | nouveau | 8 | 0 | 0 | 5 | 0/3 | 42, 11, 12 | +0.864 | 0.065 | 0 | 0 | 1.35 / 3.47 / 4.41 | 36.6 | 218.8 | 0 |
| interruption_websocket | ancien | 1 | 0 | 0 | 0 | 1/1 | — | -0.023 | 0.028 | 0 | 0 | — / — / — | 2.2 | 197.6 | 0 |
| interruption_websocket | nouveau | 1 | 0 | 0 | 0 | 0/1 | 180 | -0.022 | 0.029 | 0 | 0 | 1.22 / 5.38 / 6.54 | 36.86 | 197.5 | 0 |
| volatilite_extreme | ancien | 18 | 10 | 0 | 17 | 0/0 | — | -5.110 | 5.414 | 10 | 10 | — / — / — | 2.47 | 197.2 | 0 |
| volatilite_extreme | nouveau | 36 | 21 | 0 | 35 | 0/0 | — | -11.178 | 13.817 | 21 | 21 | 1.07 / 4.02 / 5.22 | 40.37 | 197.4 | 0 |
| marche_sans_opportunite | ancien | 0 | 0 | 0 | 0 | 0/0 | — | +0.000 | 0.000 | 0 | 0 | — / — / — | 2.28 | 197.4 | 0 |
| marche_sans_opportunite | nouveau | 0 | 0 | 0 | 0 | 0/0 | — | +0.000 | 0.000 | 0 | 0 | 2.02 / 5.78 / 7.63 | 41.51 | 197.5 | 0 |

(Net et perte max en euros pour des achats de 10 € ; « faux signaux » = positions clôturées en perte.)

Lecture :
- **Opportunités** : le nouveau moteur capte les 8 mouvements définis (délai 3 s à 9,5 min) ; l'ancien n'en capte
  qu'**un** dans la fenêtre de 15 min, et achète toujours à 11:00:00 (cause du § 2 reproduite).
- **Hausse en quelques secondes** : captée en 3 s par le nouveau moteur ; manquée par l'ancien.
- **Coupure WebSocket** (10 min) : aucune erreur de boucle, aucun doublon ; achat 3 min après le début du mouvement
  (reprise par le cycle sur bougies REST), au lieu de 38 min.
- **Marché sans opportunité** : 0 achat pour les deux moteurs (aucune transaction artificielle).
- **Doublons** (deux achats du même marché à moins de 60 s) : **0 partout**. Les « renforts » sont des achats
  ultérieurs d'une position ouverte, décidés par le cycle normal selon ses règles existantes (inchangées).
- **Ce qui est moins bon** : en **volatilité extrême** et dans la **fausse reprise**, le nouveau moteur réagit davantage
  et perd davantage avec cette sonde naïve (volatilité extrême : 36 achats contre 18, −11,18 € contre −5,11 € ; plus de transactions, plus de ventes « prématurées » au sens « le prix est
  remonté de 2 % dans les 30 min »). La réactivité amplifie la qualité — bonne ou mauvaise — du signal d'entrée ;
  c'est pourquoi aucune règle d'entrée n'est assouplie et la garde statistique reste obligatoire.
- **Latence interne** (événement → début de réévaluation) : p50 ≈ 1–2 ms, p95 ≈ 3–7 ms, p99 ≈ 4–10 ms, très en dessous
  des objectifs (médiane < 250 ms, p95 < 1 s). Durée d'une réévaluation p95 ≈ 3 ms.
- **CPU / RAM** : ≈ 40 s de CPU pour 90 min simulées à 3 marchés (≈ 0,7 % d'un cœur), contre ≈ 2,5 s pour l'ancien ;
  RSS ≈ 197 Mo (un processus par exécution), **sans croissance** pendant le scénario.

## 8. Nouvelles stratégies et sorties — données réelles (20 marchés, 1 100 jours, bougies 1 h)

Coûts inclus (frais 0,25 %, demi-écart 0,05 %, glissement 0,1 % par côté). Découpage 60 / 40 chronologique. Garde :
≥ 20 cycles, moyenne > 0 et t ≥ 2,87 (correction des tests multiples) sur la période de choix, puis période de
jugement positive.

| Stratégie (sortie standard) | n (jugement) | Moyenne (jugement) | Réussite | Validée |
|---|---|---|---|---|
| momentum | 2 932 | −0,73 % | 20 % | non |
| breakout | 2 026 | −0,73 % | 21 % | non |
| mean_reversion | 1 161 | −0,93 % | 39 % | non |
| trend_following | 1 236 | −0,98 % | 16 % | non |
| swing | 839 | −1,08 % | 33 % | non |
| rebound | 136 | +1,05 % | 53 % | non (t = 0,9 sur la période de choix) |
| **retournement** (nouvelle) | 1 043 | −1,22 % | 26 % | non |
| **creux_reprise** (nouvelle) | 2 558 | −1,29 % | 30 % | non |

Sorties (stratégies actives, période de jugement) : standard −0,802 %, suiveur_active −0,763 %, securise_suiveur
−0,778 %, **suiveur_volatilite −0,760 %**, essoufflement −0,769 %, essoufflement_suiveur −0,759 %. Les écarts entre
méthodes de sortie sont faibles (< 0,05 point) et **aucune** ne rend une stratégie rentable ; la part de ventes
« prématurées » reste ≈ 33 % quelle que soit la méthode.

**Décision :** `retournement`, `creux_reprise` et les nouvelles sorties restent **au laboratoire, désactivées**
(`ACTIVES_PAR_DEFAUT = False`). Aucune stratégie active n'est modifiée.

## 9. Défauts trouvés et corrigés pendant les tests

1. **Achat avec stop au-dessus du prix réel (P0, latent en production).** Après une chute brutale à l'intérieur d'une
   bougie 5 min, la série de décision (bougies clôturées) est en retard ; `prix_ref = max(ask, dernier, clôture)`
   retenait la clôture périmée et le stop (2,5 ATR sous cette clôture) pouvait être **au-dessus** du prix vivant.
   L'achat était revendu immédiatement par son propre stop (scénario « retournement baissier » : 3 allers-retours
   achat/vente dans la même seconde). Correction : garde-fou final `stop_sous_le_marche` avant toute soumission
   d'achat (refus si stop ≥ meilleure offre vivante). Renforcement uniquement. Effet mesuré : 12 achats / 8 ventes
   → 3 achats / 1 vente sur ce scénario.
2. **Étude de réactivité : erreur Bitvavo 205** (fenêtre ≥ 24 h) masquée par `| tee` : fenêtres de 23 h et
   `shell: bash` (pipefail) dans les workflows d'étude.
3. **Monte-Carlo : compétence fictive +1,0** sur les horizons triviaux (lissage de la référence) : référence non lissée,
   ≥ 20 issues passées, « non définie » si l'issue est triviale.
4. **Ordre des exécutions d'une même milliseconde.** Le journal relisait les exécutions par `ts, id` ; l'identifiant
   étant aléatoire, un achat et une vente enregistrés à la même milliseconde pouvaient être relus dans le désordre
   (constaté : 5 puis 21 « faux signaux » sur deux exécutions identiques du scénario de volatilité). Effets possibles :
   positions fusionnées ou résultat faux dans les cartes et marqueurs, nature « ouverture/renfort » erronée dans
   l'historique, fausse alerte « vente supérieure à la position » au rejeu du moteur d'essai. Correction : tri par
   ordre d'enregistrement (`ts, rowid`) dans `api/activite.py`, `api/app.py` (`_natures`), `api/historique.py`,
   `learning/bilan.py`, `essai/moteur.py`, `essai/verification.py`. Aucune règle financière modifiée ; test de
   non-régression (échoue avec l'ancien tri, passe avec le nouveau).
5. **Régression de tests CI** : deux tests anciens simulaient `evaluate_exit` sans l'argument `df_signal` ; simulations
   mises à jour (le code de production n'est pas affaibli).

## 9 bis. Stabilité, CPU, mémoire et réactivité (vérification avant déploiement)

| Mesure | Ancien moteur (horaire) | Nouveau moteur (glissante + événementielle) |
|---|---|---|
| Cycle de décision, 250 marchés (`scripts/mesure_moteur.py`) | 1,31 – 1,58 s | 1,43 – 2,17 s |
| Blocage maximal de la boucle | 0,13 s | 0,13 s |
| Données périmées détectées par la vigie | 0 | 0 |
| Mémoire (RSS), 250 marchés | 140,5 Mo | 144,2 Mo |
| Requêtes de bougies par passage complet | 124 | 154 (+30 pour les bougies 5 min) |

Endurance de 6 h simulées, à la seconde, en volatilité extrême (scénario le plus chargé ; 3 marchés) :
- mémoire 196,8 Mo, **croissance nulle** ;
- 0 erreur de boucle, 0 doublon ;
- latence interne p50 / p95 / p99 = 1,3 / 5,8 / 7,9 ms ; durée d'une réévaluation p95 = 4,2 ms ;
- CPU 179 s pour 21 600 s, soit ≈ 0,8 % d'un cœur.

Corrections faites à cette occasion :
- **Journal des opportunités manquées.** Il était perdu à chaque redémarrage, donc à chaque mise à jour. Son état
  complet est désormais enregistré et relu au démarrage.
- **Interrupteurs de retour à l'ancien moteur.** `NELYQOR_CADENCE_DECISION` et `NELYQOR_REACTIVITE` n'étaient pas
  transmis au conteneur du moteur. Ils le sont maintenant par `compose.yaml` (défauts inchangés).

Procédure d'installation : `docs/DEPLOIEMENT_PATCH23.md`.

## 10. Simulation Monte-Carlo (informative)

2 000 trajectoires, 60 jours d'historique 15 min, rééchantillonnage **par blocs stationnaires** (bloc moyen 6 h, garde
les grappes de volatilité) ; variantes « même régime » et « iid » pour comparaison. Horizons 15 min, 1 h, 4 h, 24 h,
7 j ; issues vert (objectif atteint après frais), rouge (stop), bleu (ni l'un ni l'autre). Calcul ≈ 0,1 s.

Calibration sur données réelles (8 marchés, origines toutes les 12 h sur 240 jours, ≈ 1 150 origines en jugement) —
compétence = 1 − Brier / Brier(climatologie passée) :

| Horizon | blocs | régime | iid |
|---|---|---|---|
| 15 min | −0,04 | +0,00 | −0,04 |
| 1 h | −0,10 | −0,02 | −0,12 |
| 4 h | −0,08 | −0,03 | −0,15 |
| 24 h | +0,03 | +0,00 | +0,02 |
| 7 j | −0,05 | −0,10 | −0,04 |

**Aucune compétence démontrée** par rapport à une simple fréquence historique. La carte l'affiche donc comme une
**illustration de la dispersion possible**, avec ses limites ; elle n'est lue ni par le moteur, ni par le portefeuille,
ni par l'exécution (testé) et ne bloque rien.

## 11. Journal des opportunités manquées et apprentissage

- Chaque mouvement haussier détecté ouvre une entrée avec ce que le moteur en a fait (achat, refus et raisons, aucun
  signal…) ; prix relevé à +5, +15, +60 min ; classement « hausse réelle » (≥ coût aller-retour) ou « fausse alerte ».
- Causes : signal tardif, aucun signal, garde statistique, risque, capital/minimum, données, latence, autre position,
  non éligible. Une hausse manquée **n'est pas** automatiquement une erreur ; seules les causes tardif / données /
  latence sont marquées « erreur probable ». Aucun seuil n'est modifié automatiquement.
- Apprentissage : positions clôturées par stratégie × condition de marché enregistrée à l'achat, après frais ;
  « échantillon suffisant » à partir de 20 positions ; meilleures et pires positions avec leurs raisons. Observation
  seulement : aucune stratégie active n'est modifiée automatiquement.

## 12. Tests

| Contrôle | Résultat |
|---|---|
| Suite Python complète (`pytest tests/`) | **1 632 réussis**, 1 ignoré, 1 échec attendu (xfail), 0 échec |
| `test_patch23_cadence.py` | 14 réussis |
| `test_patch23_opportunites.py` | 19 réussis |
| `test_patch23_scenarios.py` (sous-ensemble rapide, garde-fou stop, ordre des exécutions) | 3 réussis |
| ruff (`backend`, `tests`) | aucun défaut |
| mypy (156 fichiers) | aucun défaut |
| Banc complet des 10 scénarios × 2 moteurs | 20 exécutions, 0 erreur de boucle, 0 doublon |
| Études CI sur données réelles | cadence, réactivité, opportunités, Monte-Carlo : terminées (succès) |
| CI `nelyqor-trading` (Docker, recette) | voir le dernier passage sur la branche |

## 13. Limites et risques introduits

- **Coût CPU** : la réactivité multiplie le calcul (≈ ×15 sur le banc à 3 marchés). À 170+ marchés suivis, le budget
  par seconde (`BUDGET_REACTIF_MS`) borne le travail ; les changements de prix simples attendent la seconde suivante.
  À surveiller sur le VPS après déploiement (mesures publiées dans `reactivite`).
- **Plus de transactions dans les marchés agités** si une stratégie d'entrée est faible : la réactivité ne crée pas
  d'avantage, elle l'exécute plus tôt — dans un sens comme dans l'autre.
- **Bougie en formation** : utilisée seulement pour les réévaluations immédiates et explicitement marquée ; les
  études de validation n'utilisent que des bougies clôturées.
- **Couverture partielle** des transactions réelles (7 jours non intégralement téléchargés) et période d'étude
  limitée : les conclusions sur la réactivité ne valent que pour cette période.
- Monte-Carlo sans compétence démontrée : purement illustratif.

## 14. Ce qui reste soumis à votre décision

- Fusion de la branche (aucune fusion faite).
- Déploiement sur le VPS (aucun déploiement fait) et, au même moment, le `--nouveau-depart` déjà demandé.
- Toute activation d'une stratégie ou d'une sortie de laboratoire (aucune n'est validée sur données réelles).

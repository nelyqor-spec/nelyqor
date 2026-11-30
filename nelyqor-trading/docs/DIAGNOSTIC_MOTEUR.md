# Diagnostic du moteur (inactivité)

## Commande de diagnostic en LECTURE SEULE sur le VPS

Elle ne modifie rien : la base du moteur est ouverte en mode lecture seule.

```bash
cd /opt/nelyqor/nelyqor-trading
sudo docker compose exec -T engine python -c "
import sqlite3, json, time, collections
c = sqlite3.connect('file:/engine/engine.db?mode=ro', uri=True); c.row_factory = sqlite3.Row
now = int(time.time() * 1000); j = now - 86400000
hb = c.execute(\"select v from kv where k='engine_heartbeat'\").fetchone()
print('battement :', json.loads(hb[0]) if hb else None)
print('dernière décision :', c.execute('select max(ts) m from decisions').fetchone()['m'], '(maintenant', now, ')')
mot = collections.Counter()
for r in c.execute('select strategy, action, accepted, reasons from decisions where ts>=?', (j,)):
    rs = json.loads(r['reasons'] or '[]'); mot[(r['action'], (rs[-1] if rs else '')[:60])] += 1
print('décisions 24 h (action, dernière raison) :'); [print('  ', n, k) for k, n in mot.most_common(12)]
print('intentions 24 h :', [dict(r) for r in c.execute('select mode, side, order_type, status, count(*) n from intents where ts>=? group by 1,2,3,4', (j,))])
print('exécutions simulation :', c.execute(\"select count(*) n, max(ts) t from fills where mode='simulation'\").fetchone()[:])
print('bougies par marché (min, max, nombre) :')
for r in c.execute(\"select market, count(*) n from candles where interval='1h' group by market order by n desc limit 8\"): print('  ', r['market'], r['n'])
print('profil :', c.execute(\"select v from kv where k='profil_strategie'\").fetchone())
"
```

Lecture :
- **« seulement n signaux passés indépendants (< 20) »** en tête des raisons, et moins de 1000 bougies par marché :
  cause n° 1 (historique trop court), corrigée par le patch 1. Après la mise à jour, l'historique long est complété
  automatiquement au fil des cycles de décision.
- **Intentions `limit` / `buy` au statut `canceled`** (expirées) sans exécution : cause n° 2 (ordres limités papier
  jamais remplis), corrigée par le patch 1.
- **« espérance nette prudente … <= 0 »** : la stratégie ne montre pas d'avantage net après frais sur l'historique du
  marché. Le robot refuse alors à juste titre, et ce refus n'est pas un défaut.

## Rejeu sur données réelles (sans le VPS)

Le workflow GitHub `nelyqor-diagnostic-moteur` rejoue le **vrai** moteur de décision sur des bougies publiques de
Bitvavo : 12 marchés, 30 jours, 100 € fictifs, avec l'historique d'origine puis les quatre profils. Aucune clé, aucun
ordre, aucune base de production.

Script : `scripts/diagnostic_moteur.py`.

## Résultats (rejeu du 29/11/2026 : 30 jours réels, 12 marchés EUR les plus liquides, 100 € fictifs)

| Configuration | Signaux | Achats | Motifs de refus |
|---|---|---|---|
| Version d'origine (500 bougies) | 447 | 0 | 100 % « historique insuffisant » (médiane : 2 signaux passés indépendants, 20 exigés) |
| Patch 1 seul (3000 bougies), 4 profils | 448 | 0 | ≈ 50 % gain net insuffisant, 44 % historique insuffisant, 5 % objectif J |
| Patch 1 + 2, 4 profils | 434 | 0 | gain net insuffisant 225-226, historique insuffisant 183, objectif J 25-26 |

Espérances nettes historiques (après frais, au moins 20 signaux passés) des signaux refusés :

| Stratégie | Signaux | Espérance médiane | Part positive |
|---|---|---|---|
| momentum | 145 | −0,18 % | 35 % |
| breakout | 68 | −0,26 % | 37 % |
| trend_following | 13 | +0,41 % | 77 % (borne basse prudente ≤ 0) |
| mean_reversion | 25 | +0,98 % | 100 % (refusé par l'objectif J) |

Fréquence mesurée des baisses sur 24 h (44 955 fenêtres) : ≤ −10 % : 0,98 % ; ≤ −35 % : 0,053 %. Le scénario de
−35 % pesait jusqu'ici 4,35 % pour n = 21, soit environ 80 fois trop.

**Conclusion.**
- L'inactivité venait d'abord de deux défauts **techniques** (historique de 500 bougies, ordres limités papier jamais
  remplis) et de deux défauts **mathématiques** (krachs surpondérés, pénalité d'incertitude sans unité). Les quatre
  sont corrigés.
- Après correction, l'inactivité restante sur ces 30 jours est une **prudence justifiée** : les stratégies actives
  n'y montrent pas d'avantage net suffisant après frais. La seule positive (mean_reversion, environ 1 % par
  transaction sur environ 22 signaux) reste juste sous le seuil d'aversion au risque, même en profil Agressif.
- Aucune transaction n'est forcée et aucune protection n'est retirée. Le robot pourra acheter quand une stratégie
  montrera un avantage plus net, ou quand son historique deviendra plus fourni (plus de signaux indépendants, donc
  moins d'incertitude et moins de rétrécissement).

## PATCH 4 — gestion active du risque : avant / après (rejeu du 29/11/2026, 100 € fictifs)

Les paramètres sont fixés a priori, sans réglage sur ces fenêtres. Le rejeu achète au marché à l'ouverture suivante,
avec 0,25 % de frais et 5 points de base de glissement par exécution. Le résultat net inclut les positions encore
ouvertes en fin de fenêtre, valorisées au dernier cours.

**A. Les 30 jours déjà étudiés** (12 marchés les plus liquides)

| Profil | Achats | Ventes | Gains réalisés | Pertes réalisées | Résultat net | Perte max | Investi (moyenne) |
|---|---|---|---|---|---|---|---|
| Prudent (avant = après) | 0 | 0 | 0 | 0 | 0 % | 0 % | 0 |
| Équilibré avant | 0 | 0 | 0 | 0 | 0 % | 0 % | 0 |
| Équilibré après | 2 | 2 | 0,00 € | −0,38 € | −0,38 % | −0,6 % | 15,57 € (7,79 €) |
| Dynamique avant | 0 | 0 | 0 | 0 | 0 % | 0 % | 0 |
| Dynamique après | 6 | 6 | 0,00 € | −1,37 € | −1,37 % | −1,7 % | 53,83 € (8,97 €) |
| Agressif avant | 0 | 0 | 0 | 0 | 0 % | 0 % | 0 |
| Agressif après | 11 | 11 | 0,00 € | −2,38 € | −2,38 % | −2,7 % | 86,60 € (7,87 €) |

Motifs de refus, après le patch, en profil Agressif : historique insuffisant 175, espérance négative 133, montant sous
le minimum 38, risque (objectif J) 31.

**B. Données inédites** (marchés de rang 13 à 24, fenêtre de 30 jours terminée il y a 60 jours)

| Profil | Achats | Ventes | Gains réalisés | Pertes réalisées | Résultat net | Perte max | Investi (moyenne) |
|---|---|---|---|---|---|---|---|
| Prudent (avant = après) | 0 | 0 | 0 | 0 | 0 % | 0 % | 0 |
| Équilibré avant | 0 | 0 | 0 | 0 | 0 % | 0 % | 0 |
| Équilibré après | 3 | 1 | 0,00 € | −0,23 € | +0,49 % | −1,5 % | 15,00 € (5,00 €) |
| Dynamique avant | 0 | 0 | 0 | 0 | 0 % | 0 % | 0 |
| Dynamique après | 4 | 1 | 0,00 € | −0,24 € | +5,54 % | −4,6 % | 20,00 € (5,00 €) |
| Agressif avant | 0 | 0 | 0 | 0 | 0 % | 0 % | 0 |
| Agressif après | 11 | 8 | 0,05 € | −1,57 € | +5,65 % | −5,7 % | 57,02 € (5,18 €) |

Motifs de refus, après le patch, en profil Agressif : espérance négative 419, historique insuffisant 248, risque 92,
montant sous le minimum 72, plafonds (3 positions au plus) 18, comparateur 19.

**Lecture honnête.**
- Le patch atteint son but mécanique. Le robot ne refuse plus systématiquement : il investit des montants réduits
  (5 à 9 € en moyenne), proportionnés au profil. Prudent ne change pas, le mode réel non plus.
- Sur les 30 jours étudiés, toutes les transactions fermées sont perdantes, frais compris. La perte reste petite,
  parce que les montants sont réduits : −0,4 % à −2,4 % du capital fictif.
- Sur les données inédites, le résultat est positif (+0,5 % à +5,7 %). Il vient surtout de positions encore ouvertes
  en fin de fenêtre (gain latent) : les ventes réalisées sont presque toutes perdantes.
- Ce n'est donc **pas** une preuve de rentabilité : deux fenêtres de 30 jours, trop peu de transactions. Le profil
  Équilibré reste la valeur par défaut.
- Beaucoup de signaux restent refusés à juste titre, faute d'espérance positive : momentum et breakout sont négatifs
  après frais sur les deux fenêtres.

## PATCH 5 — stratégies multi-unités de temps : étude hors échantillon (29/11/2026)

Script : `scripts/etude_court_terme.py`. Workflow : `nelyqor-etude-court-terme`.

**Données.** Bougies 5 min réelles de Bitvavo ; 15 et 30 min reconstruites par agrégation de bougies complètes. Deux
groupes de marchés : « étudiés » (rangs 1 à 12 par volume) et « inédits » (rangs 13 à 24). Trois fenêtres consécutives
de 30 jours, soit 90 jours.

**Simulation.** Portefeuille de 100 € fictifs, 3 positions au plus, 0,25 % de frais par exécution, 10 points de base
de glissement, latence d'une bougie. Stops, objectifs et durées sont propres à chaque stratégie.

**Validation, critère fixé avant les résultats** (groupe inédit) :
- résultat net positif sur au moins 2 fenêtres sur 3 ;
- facteur de profit d'au moins 1,15 ;
- au moins 30 transactions ;
- borne basse du résultat par transaction positive ;
- baisse maximale moyenne d'au moins −15 %.

**Résultat : aucune des 24 variantes candidates n'est validée.** Elles ne sont donc PAS intégrées au moteur actif.
Les profils gardent exactement le comportement du PATCH 4.

Sélection (groupe inédit ; 90 jours au total) :

| Variante | Achats | Par jour | Gagnantes | Gains / pertes réalisés | Réalisé | Latent | Rendement moyen par fenêtre | Facteur de profit | Fenêtres positives |
|---|---|---|---|---|---|---|---|---|---|
| **Avant** momentum 1 h | 253 | 2,81 | 27 % | 40,13 / −42,70 € | −2,57 € | +1,31 € | −0,42 % | 0,94 | 1/3 |
| **Avant** breakout 1 h | 202 | 2,24 | 29 % | 38,10 / −44,60 € | −6,50 € | +6,88 € | +0,13 % | 0,85 | 2/3 |
| **Avant** mean_reversion 1 h | 79 | 0,88 | 27 % | 9,25 / −17,13 € | −7,88 € | −0,04 € | −2,64 % | 0,54 | 0/3 |
| rebond_confirme 5 min | 40 | 0,44 | 18 % | 10,95 / −8,11 € | +2,84 € | 0 | +0,95 % | 1,35 | 1/3 |
| rebond_confirme + régime 30 min | 9 | 0,10 | 22 % | 6,66 / −1,42 € | +5,24 € | 0 | +1,74 % | 4,69 | 1/3 (trop peu de transactions) |
| repli_haussier 15 min | 116 | 1,29 | 34 % | 17,68 / −21,39 € | −3,71 € | 0 | −1,23 % | 0,83 | 1/3 |
| fausse_cassure 30 min | 113 | 1,26 | 28 % | 9,90 / −19,90 € | −10,01 € | 0 | −3,34 % | 0,50 | 0/3 |
| cassure_volume + régime 5 min | 25 | 0,28 | 36 % | 3,85 / −4,27 € | −0,42 € | 0 | −0,14 % | 0,90 | 1/3 |
| repli_haussier 5 min | 195 | 2,17 | 29 % | 18,93 / −36,65 € | −17,72 € | +0,26 € | −5,82 % | 0,52 | 0/3 |

Baisse maximale moyenne par fenêtre : entre −1,2 % et −8,4 % selon la variante.

**Ce que montre l'étude.**
1. **Fréquence.** Les unités courtes donnent bien plus de transactions (jusqu'à 2 par jour). Mais avec 0,5 % de frais
   aller-retour et du glissement, la plupart perdent : 15 à 36 % de transactions gagnantes, facteur de profit
   inférieur à 1.
2. **Rebonds.** Le « rebond confirmé » est la seule famille positive sur les marchés inédits (facteur de profit 1,35 à
   4,7). Mais il est négatif ou nul sur le groupe étudié, positif sur une seule fenêtre et fondé sur 9 à 40
   transactions : non démontré.
3. **Sélection par régime.** Elle réduit les pertes de la plupart des variantes (moins d'entrées dans les mauvais
   régimes), sans les rendre rentables.
4. **Stratégies 1 h actuelles.** Elles sont aussi déficitaires sur ces 90 jours. Le marché de la période est
   défavorable aux stratégies d'achat seul après frais.

**Conséquences.**
- Rien n'est activé : augmenter le nombre de transactions avec ces règles aurait dégradé le rapport rendement/risque.
- Le rebond confirmé est retenu comme **hypothèse prioritaire du laboratoire**. Il sera à réévaluer quand de nouvelles
  données inédites s'accumuleront, sur des fenêtres plus nombreuses.
- Limite des rejeux : ordres au marché avec 10 points de base de glissement fixe, sans profondeur réelle du carnet.
  Les ordres limités pourraient réduire les coûts ; c'est la piste la plus prometteuse pour les unités courtes.

## PATCH 6 — Protection des investissements et canal de commandes

### Incident 1 : TIA-EUR non protégée (29/11/2026 20:08:57, simulation, profil Agressif)

**Cause confirmée.** Le PATCH 4 arrondissait un petit montant au minimum d'**achat** Bitvavo (5 €). Le stop, placé 2,5 ATR sous le
prix, porte sur la même quantité : 16,01802091 TIA × 0,303556 € = **4,86 € < 5 €**, minimum que Bitvavo exige aussi pour l'ordre
stop (et pour toute vente). La position était achetable mais ni protégeable ni revendable.

**Corrections.**
- `sizing.min_achat_protegeable` : montant minimal calculé **avant l'achat**, par crypto, à partir du stop visé : quantité reçue
  au pire cas (prix × (1 + écart + 0,5 % de glissement)), arrondie vers le bas, telle que quantité × stop ≥ minimum Bitvavo × 1,01
  et quantité ≥ minimum en base. Pour TIA au moment de l'incident : **≈ 5,21 €** au lieu de 5 €.
- `size_buy` : le minimum effectif est le plus grand du minimum d'achat et du minimum protégeable. Le montant y est porté
  seulement si **tous** les plafonds durs le permettent (trésorerie après réserve, position max, exposition, ordre max, profondeur,
  perte de stress). Sinon l'achat est **refusé** avec une explication chiffrée (minimum protégeable et plafond le plus bas). Un
  montant déjà au-dessus est inchangé : le robot n'est pas rendu plus prudent.
- Protection **immédiate** : stop posé et relu chez le simulateur dans le cycle même de l'achat au marché, et dès qu'un achat
  limité est exécuté (en tout ou partie), sans attendre le cycle de décision suivant.
- Positions déjà ouvertes et trop petites (comme TIA) :
  - le stop est **relevé** (jamais abaissé) au plus petit déclencheur valide s'il reste au moins 0,3 % sous le prix ;
  - sinon la position reste affichée **non protégée** avec un motif précis (quantité × stop, déclencheur valide minimal, prix) ;
  - elle reste surveillée : vente par le moteur au stop dès que la vente est possible (≥ 5 €) ; sous 5 € elle est invendable
    chez Bitvavo, quoi qu'on fasse ;
  - aucun renforcement automatique ; l'historique est conservé.
- Le simulateur garde les minimums de Bitvavo (aucun contournement).

**Position TIA actuelle sur le VPS.** Après déploiement, elle ne pourra être protégée par un stop natif que si le cours monte assez
pour qu'un stop relevé (≈ 0,3128 €) soit sous le prix. D'ici là, l'alerte reste affichée avec son motif exact. Elle n'est ni
effacée ni renforcée.

### Incident 2 : « Canal de commandes saturé » (20:03:25)

**Cause.**
- **Fausse alerte.** L'alerte se déclenchait dès que **5** commandes étaient lues, alors que la lecture est elle-même plafonnée
  à 5 : cinq commandes légitimes suffisaient.
- **Accumulation probable** (déduite du code, journaux du VPS non consultés). Le canal n'était lu qu'au début de chaque cycle.
  Or le premier cycle après une mise à jour charge 3 000 bougies sur 20 marchés et peut durer plusieurs minutes. Pendant ce
  temps, l'iPhone n'obtient pas de réponse sous 45 s et le propriétaire renouvelle sa demande de profil.

**Corrections.**
- Réglages répétés (profil, filtres) : seule la **dernière** demande en attente est appliquée ; les précédentes sont journalisées
  « remplacées » sans consommer le quota.
- L'alerte n'est émise qu'en cas de **vraie** saturation (plus de 5 commandes restant en attente).
- Canal relu au moins toutes les 2 s pendant un long chargement de bougies.
- L'arrêt d'urgence reste traité en premier, quel que soit le volume.

### Tests (`tests/test_patch6_protection.py`, base isolée)

- Cas TIA reproduit : l'ancien dimensionnement donnait une position non protégeable.
- Minimum protégeable calculé par crypto, selon la distance au stop.
- Achat porté au minimum protégeable sous les plafonds durs ; refus expliqué quand aucune taille n'est compatible.
- Bout en bout sur 100 € (profil Agressif) :
  - achat ;
  - stop confirmé dans le même cycle, et valide (quantité × stop ≥ 5 €) ;
  - baisse, exécution du stop, vente ;
  - trésorerie exacte, frais compris ;
  - plafond de position respecté.
- Exécutions partielles :
  - 30 TIA : protégée immédiatement ;
  - 10 TIA : signalée non protégeable, motif précis, notification.
- Commandes :
  - sept changements de profil, un de filtres et un STOP : STOP traité en premier, dernier profil appliqué, aucune fausse
    alerte ;
  - vraie saturation toujours signalée ;
  - commandes traitées pendant un long chargement de bougies.
- Les quatre profils sont inchangés.

Suite complète : 904 réussis, 1 ignoré (modèle de traduction réel, vérifié en CI) ; ruff et mypy sans erreur.

**Limite.** Un achat limité exécuté en partie pour un très petit montant (carnet mince) peut encore laisser une quantité sous
le minimum de stop. Elle est alors signalée tout de suite, jamais affichée protégée, puis protégée dès que le reste de l'ordre
s'exécute ; l'ordre limité expire au bout de 15 minutes.

## PATCH 7 — Graphique du capital et qualité des actualités (aucun changement du moteur ni des stratégies)

**Graphique.**
- Nouveau point d'accès en lecture seule `GET /api/portfolio/courbe?periode=24h|7j|30j|90j|tout`. Il ne renvoie **que** des
  instantanés réels du moteur : un par intervalle, le dernier de l'intervalle, au plus environ 360 points. Aucun point n'est
  interpolé, lissé ou inventé.
- La ligne de référence vaut le capital initial plus les apports fictifs enregistrés. Les repères d'achat (▲) et de vente (▼)
  sont les exécutions réelles de la période.
- Courbe fine (1,6 px) avec un dégradé discret. Elle est verte si la performance de la période, apports exclus, est positive ou
  nulle, rouge sinon.
- Échelle : l'écart vertical couvre au moins 2 % du capital, référence incluse, donc une perte de quelques centimes reste petite.
  L'abscisse suit le temps réel.
- Toucher : montant, date, heure, et l'achat ou la vente à cet instant. Le défilement vertical de la page est conservé.
- La période choisie est mémorisée. Le graphique s'actualise toutes les 30 s avec l'accueil.
- Numéro de version du cache de l'application : 20261130-1.

**Actualités.**
- Langue détectée **par texte** : un titre français suivi d'un extrait anglais n'est plus affiché mélangé. Un texte « français »
  contenant des phrases anglaises est traduit.
- Contrôle « anglais résiduel » : une traduction encore mélangée est écartée et l'original est affiché, comme avant.
- Noms de cryptos, tickers, plateformes et termes financiers (ETF, DeFi, staking, stablecoin, SEC…) doivent être conservés tels
  quels. Sinon, un 2ᵉ essai protège ces termes par des repères neutres ; en cas d'échec, la traduction est écartée.
- Typographie française (espaces fines avant : ; ? !) et quelques corrections sûres de vocabulaire (« pièce stable » →
  stablecoin, « jalonnement » → staking…).
- Cache versionné : les anciennes traductions, faites sans ces contrôles, sont refaites progressivement dans le budget de temps
  habituel.
- Sources, dates, liens originaux et impact (dont « Indéterminé ») inchangés. Aucun service payant.

Tests : `tests/test_patch7_graphique_actus.py` (7 tests). Suite complète : 911 réussis, 1 ignoré. Le modèle de traduction réel
est contrôlé par le workflow `nelyqor-traduction`, avec des phrases témoins difficiles (Chainlink, Tether, staking, BTC…).

## PATCH 9 — Fiche détaillée des positions (maquette validée) et corrections visuelles

Aucun changement des stratégies ni des décisions financières.

**Moteur (affichage seulement, ne lève jamais).**
- Bougies des positions **détenues** publiées pour 1 min, 5 min, 15 min, 1 h, 4 h et 1 j (300 au plus). Requêtes Bitvavo
  publiques :
  - 1 min : chaque minute ;
  - 5 min et 15 min : toutes les 5 min ;
  - 1 h, 4 h et 1 j : depuis l'historique déjà en mémoire, sans requête ;
  - au plus 3 requêtes par position et par minute, 10 positions au plus. Les bougies des positions vendues sont effacées.
- La **décision d'achat réelle** est archivée à l'ouverture (`positions_ouvertures`, 300 dernières) : raisons,
  risque, confiance, espérance nette, signaux, t, régime, coûts, objectifs statistiques, stop visé, règles de sortie.
  Les positions ouvertes avant ce patch n'ont pas de décision archivée : la fiche le dit, sans rien reconstituer.

**API (lecture seule).**
- `GET /api/positions/{marché}` : bougies, décision d'ouverture, état de protection, ordres de protection, exécutions,
  positions clôturées.
- `GET /api/positions/cloturees` : positions reconstituées **depuis le journal des exécutions**, frais inclus.

**iPhone.**
- Cartes de position cliquables : logo, cours, prix moyen d'achat, rendement latent, stratégie, « Protégée » ou
  « Non protégée », flèche. Une position non protégée affiche toujours sa raison exacte et précise si le stop visé est un
  calcul, PAS un ordre actif.
- Fiche à 4 onglets (Graphique, Détails, Analyse, Historique).
- Chandeliers sur canvas, sans bibliothèque externe :
  - zoom par pincement ou molette, déplacement, lecture tactile, plein écran ;
  - lignes : entrée en bleu, stop en rouge (pointillé fin s'il n'est **pas** actif), prix actuel, objectif **statistique**
    en vert clair pointillé (« pas un ordre ») ;
  - zones de gain et de perte potentiels.
- Aucun Take Profit fixe n'existe dans le moteur actif : la fiche indique « sortie dynamique ».
- Scénarios **après frais de vente** :
  - favorable : objectif statistique, étiqueté comme tel ;
  - défavorable : au stop, actif ou visé, « non garanti (glissement) » ;
  - ratio rendement/risque.
- Prix : 6 chiffres significatifs sous 1 €, donc PUMP s'affiche 0,002365 € au lieu de 0,00 €. Un prix positif n'est jamais
  affiché nul.
- Logos à 4 lettres (PUMP) réduits pour rester dans leur cercle.
- Positions clôturées consultables (Capital, et onglet Historique de la fiche). Version du cache de l'application :
  20261201-1.

Tests : `tests/test_patch9_positions.py` (4 tests). Suite complète : 931 réussis, 1 ignoré. Contrôle iPhone 13 en mode
démo : aucun débordement horizontal, aucune erreur JavaScript.

## PATCH 10 — Synchronisation et lisibilité des graphiques (affichage seulement)

**Cause du décalage (confirmée dans le code).**
- En 1 h, 4 h et 1 j, les bougies venaient de l'historique du moteur. Celui-ci ne garde que des bougies **clôturées** et ne
  se rafraîchit que lorsque la dernière a 2 h : le dernier chandelier avait donc jusqu'à 2 à 3 h de retard, sans bougie en
  cours.
- En 1, 5 et 15 min, les bougies avaient 1 à 5 min de retard, et le cours affiché n'était publié qu'une fois par minute.

**Corrections.**
- Toutes les unités sont lues chez Bitvavo, triées dans l'ordre chronologique. La dernière bougie est celle **en
  formation** (données réelles).
- Fréquence de lecture : 1 min chaque minute ; 5 min, 15 min et 1 h toutes les 5 min ; 4 h et 1 j toutes les 15 min.
  Cela fait environ 1,7 requête publique par position et par minute.
- Cours en direct publié à chaque cycle, depuis le ticker **déjà lu** : aucune requête en plus. Un point d'accès léger
  `/api/positions/{marché}/prix` est interrogé toutes les 10 s.
- Bougie en formation :
  - dessinée en pointillés et signalée « en cours » à la lecture tactile ;
  - mise à jour avec le dernier cours réel s'il tombe dans sa période ;
  - jamais de bougie créée, jamais de valeur inventée.
- Heure des dernières données (cours et bougies) affichée sous le graphique.
- Axe des prix :
  - largeur **mesurée** sur les libellés : aucune valeur coupée, en portrait comme en plein écran ou en paysage ;
  - pas « rond » et décimales suffisantes pour les faibles valeurs (0,0023 / 0,0024…) ;
  - au moins 4 graduations, 22 px d'écart minimum, aucune superposition avec l'étiquette du cours ;
  - étiquettes des niveaux écartées automatiquement.
- Axe du temps : repères ronds à l'**heure locale** de l'iPhone, adaptés à l'unité et au zoom (heures, demi-heures, jours ;
  date seule à minuit).
- Actualisation : les nouvelles données mettent à jour le graphique **sans** réinitialiser le zoom ni la position, qui
  reste collée au présent si l'on y était. Le dessin passe par `requestAnimationFrame`, et le plein écran bloque le
  défilement de la page.

Tests : `tests/test_patch10_graphiques.py` (3 tests). L'attente du test du PATCH 9 sur les requêtes est mise à jour
(changement voulu). Suite complète : 934 réussis, 1 ignoré. Affichage vérifié sur iPhone 13 (portrait, plein écran,
paysage) avec des prix de l'ordre de PUMP : aucun débordement, aucune erreur JavaScript.

**Complément PATCH 10 — ordre des bougies, période d'affichage, étiquettes.**
- **Heures dans l'ordre inverse (15 min, et aussi 1 et 5 min) : cause confirmée.** Bitvavo renvoie les bougies de la plus
  récente à la plus ancienne, et la version installée (PATCH 9) les publiait telles quelles.
  - Le moteur les trie par horodatage croissant et garde **un seul** chandelier par horodatage.
  - L'iPhone refait le même tri et le même dédoublonnage (`preparerBougies`) avant tout dessin : la plus récente est
    toujours à droite.
- **Période affichée indépendante de l'unité** des chandeliers :
  - périodes : 1 h, 6 h, 24 h, 7 j, 30 j, 90 j ;
  - une période n'est proposée que si elle donne de 6 à 300 chandeliers ;
  - défauts : 1 min → 1 h, 5 min → 6 h, 15 min → 24 h, 1 h → 7 j, 4 h → 30 j, 1 j → 90 j.
- **Étiquettes** d'entrée, de stop, d'objectif ET du cours actuel écartées d'au moins 20 px, avec un petit trait de rappel
  vers leur ligne. Les graduations de l'axe s'effacent sous l'étiquette du cours.
- **Tests** : six unités livrées à l'envers et avec doublon → ordre croissant, sans doublon, plus récente à droite.
  Passage à minuit (date affichée). Dernier chandelier = cours actuel. Périodes par défaut valides.
- **Vérification iPhone 13** : les six unités, sélection des périodes, lecture tactile de la bougie la plus récente à
  droite, plein écran portrait et paysage.

Suite complète : 935 réussis, 1 ignoré.

## PATCH 11 — Synchronisation des positions et de la comptabilité (aucune stratégie modifiée)

**1. Position soldée restée « ouverte » (PUMP-EUR) : cause confirmée.** Quand le stop vend la position dans le simulateur ou
chez l'échange entre deux cycles, la fiche `position_meta` (stratégie, stop) n'était jamais retirée. L'iPhone affichait
donc toute fiche, même sans quantité.

Corrections :
- **Moteur** : la fiche est retirée dès que le journal confirme qu'aucune quantité n'est détenue ET qu'aucun achat n'est
  en attente. Son état de protection (alerte devenue obsolète) est retiré en même temps.
- **API** : seules les positions réellement détenues, protégées ou avec un achat en attente sont publiées.
- L'historique est conservé : exécutions, positions clôturées, décision d'ouverture.
- **Ventes partielles et complètes** : chaque exécution reçoit sa nature (ouverture, renfort, vente partielle, vente
  complète), calculée d'après la quantité détenue avant et après. Elle est affichée dans les dernières transactions,
  l'historique et la fiche.

**2. Incohérence financière (capital 99,66 €, total −0,34 €, réalisé −0,15 €, latent +4,92 €) : cause confirmée.**
- Le réalisé venait du journal des exécutions, à jour.
- Le capital, le total et le latent venaient de la **dernière valorisation du moteur** (un relevé par minute), prise
  **avant** la vente : elle contenait encore PUMP. Le latent comptait donc la valeur d'une position déjà vendue.
- L'écart était détecté, mais les montants périmés restaient affichés comme actuels.

Correction : dès qu'une exécution ou un apport est plus récent que la dernière valorisation, le capital, le latent et le
total sont **recalculés** depuis le journal (trésorerie, quantités, coûts, frais) et les derniers cours publiés. Si un cours
manque, ces montants ne sont **pas** affichés : la mention « valorisation en cours de mise à jour » les remplace. Le
total est toujours égal à réalisé + latent.

**3. Décimales.** Dernières transactions et historique : prix à 6 chiffres significatifs (0,0023 € et non 0,00 €), quantités
au format français.

**4. Apports.** Le résultat est toujours calculé ainsi : capital − capital initial − apports nets. Un apport de 500 € augmente
le capital de 500 € et laisse le résultat inchangé (test). Le rendement, la courbe du capital (ligne de référence) et le
bilan restent corrigés des apports. Capital, positions, historique et profil Agressif sont conservés.

Tests : `tests/test_patch11_synchro.py` (7 tests, dont l'incident PUMP reproduit et l'apport de 500 €). Deux attentes de
la phase 7 sont mises à jour : avant, un total périmé était affiché avec un écart ; désormais il n'est plus affiché comme
actuel. Suite complète : 942 réussis, 1 ignoré.

## PATCH 12 — Fluidité de l'application iPhone (aucun changement du moteur, des stratégies ni de l'authentification)

**Cause du délai (≈ 2 s).** `go()` appelait `render()`, qui **attendait toutes les réponses du serveur** (4 à 7 requêtes
selon l'onglet, certaines enchaînées) avant d'afficher quoi que ce soit. Les mêmes données étaient rechargées à chaque
visite, et deux rendus pouvaient se croiser.

**Corrections (frontend/app.js).**
- **Couche réseau :**
  - une requête identique en cours est partagée (aucun doublon) ;
  - les dernières réponses sont gardées **en mémoire seulement**. La page s'affiche aussitôt, puis est relue en
    arrière-plan si elle a plus de 8 s ; un bandeau indique l'âge (« Données d'il y a … s — actualisation… ») ;
  - aucune donnée ancienne n'est présentée comme actuelle ;
  - toute commande vide le cache, la déconnexion aussi ;
  - jamais de cache pour la session, le sel de signature, l'état des commandes et les exports.
- **Navigation :**
  - l'onglet réagit immédiatement, avec un retour visuel à la pression ;
  - un squelette s'affiche après 90 ms si aucune donnée n'est encore en mémoire ;
  - un rendu plus récent annule toujours un rendu plus ancien ;
  - la page n'est reconstruite que si son contenu a changé ;
  - la position de défilement est conservée par onglet, et le zoom des graphiques aussi (PATCH 10) ;
  - aucune mise à jour automatique pendant une saisie, une feuille ouverte ou le plein écran.
- **Préchargement** des pages principales, une seule fois, une requête à la fois, 1,5 s après le premier affichage.
- **Commandes :**
  - affichage immédiat (« Envoi au robot… », puis « en attente de la confirmation du moteur ») ; **jamais** « Fait »
    avant la confirmation ;
  - double pression ignorée ;
  - une même commande n'est jamais envoyée deux fois en parallèle ;
  - l'**arrêt d'urgence** n'est jamais bloqué et sa fenêtre de confirmation n'est jamais écrasée par une autre commande,
    dont le résultat s'affiche alors dans une notification discrète. C'était un défaut révélé par le test.

**Mesures** (`scripts/perf_pwa.cjs` : iPhone 13 simulé, processeur ralenti ×4, 4G simulée : 170 ms aller-retour,
300 ms de traitement serveur, 9 Mbit/s ; API simulée avec les données de démo) — délai entre la pression sur l'onglet et
l'affichage du contenu :

| Onglet | Avant (1re / 2e visite) | Après (1re / 2e visite) |
|---|---|---|
| Marchés | 520 / 501 ms | 22 / 15 ms |
| Actus | 507 / 494 ms | 507* / 18 ms |
| Stratégies | 519 / 510 ms | 20 / 16 ms |
| IA | 488 / 486 ms | 99** / 8 ms |
| Réglages | 976 / 964 ms | 10 / 15 ms |
| Accueil | 512 / 502 ms | 35 / 19 ms |

Réaction de l'onglet à la pression : moins de 11 ms avant comme après.

\* Préchargement d'Actus pas encore arrivé lors de la toute première visite : un squelette s'affiche à 90 ms.
\*\* Squelette affiché, puis contenu dès l'arrivée des données.

**Parcours iPhone** (`scripts/fonctionnel_pwa.cjs`) : vérifié sans aucune erreur JavaScript.
- les 6 onglets, la fiche de position et ses 4 onglets ;
- le défilement retrouvé (600 px) ;
- la commande « en attente du moteur », puis « Fait » après confirmation seulement ;
- la double pression : un seul envoi ;
- l'arrêt d'urgence envoyé pendant une autre commande.

Tests : `tests/test_patch12_fluidite.py`. Suite complète : 945 réussis, 1 ignoré.

## PATCH 13 — Sécurisation des petites positions (aucune stratégie ni montant d'investissement modifié)

### Vérification de la documentation officielle de Bitvavo (lue le 30/11/2026, aucune transaction réelle)
Pages lues : create-order, errors, order-lifecycle (docs.bitvavo.com).

| Point | Constat |
|---|---|
| Minimum de vente | Erreur **212** : `amount is below the minimum for this market` (`minOrderInBaseAsset`). Erreur **217** : `amountQuote is below the minimum for this market` (`minOrderInQuoteAsset`). **Aucune exception documentée** pour vendre tout le solde sous ce minimum, ni de conversion des petits restes. |
| Types d'ordres | market, limit, stopLoss, stopLossLimit, takeProfit, takeProfitLimit. **RFQ / conversion : absents de ces pages** (non confirmé). `disableMarketProtection` est déprécié et doit valoir `false`. |
| Stop déjà accepté | Il démarre en `awaitingTrigger`, passe en `new` au déclenchement, puis finit `filled`, `partiallyFilled`, `canceled` (avec `restatementReason`) ou `expired`. **Que le minimum soit revérifié au déclenchement n'est pas documenté : point INCERTAIN.** |
| Exécution d'un ordre au marché | Il peut **expirer** (pas de contrepartie, liquidité ou solde insuffisants). La protection contre le glissement peut **arrêter l'exécution** hors de la fourchette admise, ce qui laisse un reste. |

**Conclusion.** Aucune méthode fiable, confirmée par l'API, ne permet de vendre une position sous le minimum. La limitation est
assumée, et le risque est géré de façon **prudente**.

### Corrections
- **Simulateur.** Un stop déclenché dont la valeur d'exécution est sous le minimum n'est **pas** exécuté : il est annulé avec le
  motif `belowMinimumAtTrigger` (hypothèse prudente). La simulation ne promet donc jamais une sortie que l'échange pourrait
  refuser. Ce comportement est réglable (`STOP_SOUS_MINIMUM_EXECUTE`).
- **Pose des stops.** Un stop n'est posé que s'il peut réellement s'exécuter : jamais quand la valeur ACTUELLE est sous le
  minimum, ni quand le cours est déjà sous le niveau du stop. **Défaut corrigé, révélé par les tests** : un stop était reposé
  au-dessus du cours, se redéclenchait, s'annulait… en boucle, et la position était affichée à tort comme « protégée ».
- **Sortie de protection.**
  - Le Guardian refuse une vente sous le minimum **avant** d'annuler le stop : la protection existante est conservée.
  - Après un refus ou une panne **après** l'annulation, le stop est reposé aussitôt, puis un **délai de garde de 15 min**
    empêche les tentatives répétées.
  - Aucun rachat automatique pour atteindre le minimum.
- **Stop déclenché entre deux cycles.** L'état de la protection est réévalué dans le cycle même.
- **États publiés.**
  - Protection active.
  - Protection déclenchée, vente en cours.
  - Vente exécutée (historique, « Vente complète »).
  - Vente impossible sous le minimum : position résiduelle NON protégée.
  - Reste négligeable (≤ 0,01 €), sans alerte.
- **Notification.** La perte de protection est notifiée immédiatement ; un reste négligeable ne l'est pas.
- **Procédure de récupération** des positions non protégées (ex. TIA-EUR), à chaque cycle et après un redémarrage (tout est
  relu du journal) :
  1. poser une protection valide, ou relever le stop au minimum valide (PATCH 6) ;
  2. sinon, si la vente intégrale est autorisée (quantité et valeur au moins égales aux minimums, marge de 1 %), **vendre
     intégralement**. La vente passe par le Guardian, une seule à la fois, avec le délai de garde ;
  3. sinon, **surveiller** : l'heure de la dernière vérification est publiée, et un nouvel essai a lieu au cycle suivant.

  Jamais de renforcement ; la position n'est jamais masquée ; comptabilité et historique conservés. La vente n'est tentée que
  pour une impossibilité **structurelle** (minimum), jamais pour un refus passager.

### Tests (`tests/test_patch13_petites_positions.py`, 11 scénarios, simulateur papier)
- Position de 6 € qui chute à 4,50 €.
- Position de 10 € qui chute à 2 €.
- Stop déclenché avec 13 % de glissement : vente unique, frais et trésorerie exacts.
- Vente partielle (carnet mince) laissant moins de 5 €.
- Reste ≤ 0,01 € : état et absence de notification.
- Panne réseau après annulation : stop reposé, délai de garde, puis une seule vente.
- Vente sous le minimum refusée AVANT toute annulation.
- Redémarrage pendant une position résiduelle.
- Récupération : surveillance, redémarrage, vente intégrale dès qu'elle est permise.
- Récupération : protection valide préférée à la vente.

**Conservation des protections après une mise à jour** : couverte par les tests existants (redémarrage avec position ouverte,
reconstruction depuis le journal ; mise à jour avec retour automatique, phase 8).

### Limites restantes
- Comportement réel de Bitvavo pour un stop déclenché sous le minimum : **incertain** (non documenté). Le simulateur suppose
  le pire.
- Une position sous le minimum reste **invendable et non protégeable** tant que son cours ne remonte pas. Aucun moyen
  documenté ne permet de la vendre ; elle reste affichée, surveillée et notifiée.
- RFQ / conversion : non documentés dans les pages officielles lues, donc non utilisés.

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

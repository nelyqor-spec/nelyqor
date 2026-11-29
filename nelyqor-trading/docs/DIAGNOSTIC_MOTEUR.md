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

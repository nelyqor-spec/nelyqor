<!-- Résultats copiés du journal CI « donnees-et-laboratoire », commit 0312650, 2026-12-01 ; 10 marchés EUR (BTC, ETH, SOL, XRP, ADA, DOGE, LTC, DOT, LINK, AVAX), 1 h et 15 min sur 1100 jours, 1 j sur 3000 jours. -->
# Étude PATCH 15 — RÉEL — API publique Bitvavo (bougies), aucune donnée reconstituée

Stratégies examinées : 15 (seuil t de construction corrigé des tests multiples).

## anciennes (1h, 10 marchés)
Référence période finale : achat-conservation -19.088% ; euros 0 %.

| stratégie | n constr. | esp. constr. | t | n finale | esp. finale | P(≤0) | esp. dégradée | verdict |
|---|---|---|---|---|---|---|---|---|
| ancienne_momentum | 2110 | -0.818% | -12.30 | 939 | -0.783% | 1.0 | -1.692% | non retenue (sélection/validation) |
| ancienne_breakout | 1516 | -0.674% | -7.73 | 659 | -0.842% | 1.0 | -1.749% | non retenue (sélection/validation) |
| ancienne_mean_reversion | 637 | -0.629% | -5.55 | 334 | -1.022% | 1.0 | -1.847% | non retenue (sélection/validation) |
| ancienne_trend_following | 796 | +0.153% | 0.44 | 380 | -0.617% | 0.899 | -1.518% | non retenue (sélection/validation) |
| ancienne_swing | 575 | -0.825% | -4.83 | 267 | -0.930% | 1.0 | -1.718% | non retenue (sélection/validation) |
| ancienne_rebound | 144 | +0.376% | 0.54 | 4 | +0.225% | 0.362 | -1.584% | non retenue (sélection/validation) |

## court (15m, 10 marchés)
Référence période finale : achat-conservation -18.042% ; euros 0 %.

| stratégie | n constr. | esp. constr. | t | n finale | esp. finale | P(≤0) | esp. dégradée | verdict |
|---|---|---|---|---|---|---|---|---|
| court_cassure_volume | 4310 | -0.776% | -27.52 | 2067 | -0.818% | 1.0 | -1.709% | non retenue (sélection/validation) |
| court_rebond_support | 2827 | -0.814% | -26.45 | 1321 | -0.702% | 1.0 | -1.655% | non retenue (sélection/validation) |
| court_volume_soutenu | 3778 | -0.847% | -40.40 | 1657 | -0.787% | 1.0 | -1.690% | non retenue (sélection/validation) |

## moyen (1h, 10 marchés)
Référence période finale : achat-conservation -19.088% ; euros 0 %.

| stratégie | n constr. | esp. constr. | t | n finale | esp. finale | P(≤0) | esp. dégradée | verdict |
|---|---|---|---|---|---|---|---|---|
| moyen_reprise_correction | 1328 | -0.862% | -6.86 | 575 | -0.790% | 1.0 | -1.720% | non retenue (sélection/validation) |
| moyen_continuation | 540 | +0.085% | 0.23 | 234 | -0.423% | 0.7385 | -1.315% | non retenue (sélection/validation) |
| moyen_retour_moyenne_range | 123 | -0.881% | -3.58 | 69 | -1.011% | 1.0 | -1.951% | non retenue (sélection/validation) |

## long (1d, 10 marchés)
Référence période finale : achat-conservation -63.340% ; euros 0 %.

| stratégie | n constr. | esp. constr. | t | n finale | esp. finale | P(≤0) | esp. dégradée | verdict |
|---|---|---|---|---|---|---|---|---|
| long_cassure | 68 | +26.270% | 2.19 | 28 | -1.901% | 0.7365 | -4.105% | non retenue (sélection/validation) |
| long_accumulation | 53 | +20.565% | 2.28 | 20 | +3.684% | 0.3535 | +1.536% | non retenue (sélection/validation) |
| long_retournement | 88 | +15.464% | 2.28 | 42 | -1.212% | 0.6435 | -1.989% | non retenue (sélection/validation) |

## Conclusion
AUCUN avantage robuste démontré après frais, corrections des tests multiples et période finale réservée. Recommandation : ne rien activer ; conserver les euros est la référence.

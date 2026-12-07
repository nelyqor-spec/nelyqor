# PATCH 23 — scénarios du moteur complet (données SYNTHÉTIQUES)

Mécanique seulement : aucun résultat ci-dessous n'est une preuve de rentabilité.

| Scénario | Moteur | Achats | Ventes | Doublons | Renforts | Opport. manquées | Délai détection (s) | Net (€) | Perte max (€) | Faux signaux | Ventes prématurées | Latence p50/p95/p99 (ms) | CPU (s) | RSS (Mo) | Erreurs |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| chute_puis_rebond | ancien | 1 | 0 | 0 | 0 | 1/1 | — | -0.023 | 0.028 | 0 | 0 | — / — / — | 2.32 | 159.7 | 0 |
| chute_puis_rebond | nouveau | 3 | 0 | 0 | 2 | 0/1 | 560 | +0.814 | 0.011 | 0 | 0 | 1.14 / 5.75 / 8.16 | 40.3 | 159.8 | 0 |
| fausse_reprise_puis_chute | ancien | 0 | 0 | 0 | 0 | 0/0 | — | +0.000 | 0.000 | 0 | 0 | — / — / — | 1.67 | 220.9 | 0 |
| fausse_reprise_puis_chute | nouveau | 1 | 1 | 0 | 0 | 0/0 | — | -0.347 | 0.347 | 1 | 0 | 2.06 / 5.08 / 8.94 | 39.57 | 268.2 | 0 |
| hausse_rapide_quelques_secondes | ancien | 1 | 0 | 0 | 0 | 1/1 | — | -0.023 | 0.028 | 0 | 0 | — / — / — | 2.46 | 223.9 | 0 |
| hausse_rapide_quelques_secondes | nouveau | 3 | 0 | 0 | 2 | 0/1 | 3 | +0.133 | 0.064 | 0 | 0 | 1.08 / 4.40 / 5.98 | 40.27 | 271.6 | 0 |
| cassure_de_resistance | ancien | 1 | 0 | 0 | 0 | 1/1 | — | -0.068 | 0.094 | 0 | 0 | — / — / — | 2.41 | 268.2 | 0 |
| cassure_de_resistance | nouveau | 3 | 0 | 0 | 2 | 0/1 | 100 | +0.261 | 0.248 | 0 | 0 | 1.18 / 4.82 / 6.26 | 42.7 | 270.2 | 0 |
| longue_tendance_haussiere | ancien | 3 | 0 | 0 | 2 | 1/1 | — | +0.703 | 0.026 | 0 | 0 | — / — / — | 2.93 | 310.3 | 0 |
| longue_tendance_haussiere | nouveau | 3 | 0 | 0 | 2 | 0/1 | 571 | +2.221 | 0.021 | 0 | 0 | 1.31 / 5.89 / 7.01 | 41.79 | 310.3 | 0 |
| retournement_baissier_brutal | ancien | 0 | 0 | 0 | 0 | 1/1 | — | +0.000 | 0.000 | 0 | 0 | — / — / — | 2.19 | 270.2 | 0 |
| retournement_baissier_brutal | nouveau | 3 | 1 | 0 | 2 | 0/1 | 139 | -1.341 | 1.920 | 1 | 0 | 2.29 / 6.70 / 8.58 | 42.71 | 270.2 | 0 |
| opportunites_a_des_heures_differentes | ancien | 3 | 0 | 0 | 0 | 2/3 | 480 | -0.070 | 0.083 | 0 | 0 | — / — / — | 3.64 | 310.3 | 0 |
| opportunites_a_des_heures_differentes | nouveau | 8 | 0 | 0 | 5 | 0/3 | 42, 11, 12 | +0.864 | 0.065 | 0 | 0 | 1.11 / 2.68 / 4.67 | 36.4 | 334.0 | 0 |
| interruption_websocket | ancien | 1 | 0 | 0 | 0 | 1/1 | — | -0.023 | 0.028 | 0 | 0 | — / — / — | 2.86 | 270.2 | 0 |
| interruption_websocket | nouveau | 1 | 0 | 0 | 0 | 0/1 | 180 | -0.022 | 0.029 | 0 | 0 | 1.09 / 3.96 / 5.02 | 35.0 | 278.8 | 0 |
| volatilite_extreme | ancien | 18 | 10 | 0 | 17 | 0/0 | — | -5.110 | 5.414 | 10 | 10 | — / — / — | 2.45 | 334.0 | 0 |
| volatilite_extreme | nouveau | 36 | 21 | 0 | 35 | 0/0 | — | -11.178 | 13.817 | 5 | 21 | 0.91 / 3.82 / 5.03 | 34.97 | 334.0 | 0 |
| marche_sans_opportunite | ancien | 0 | 0 | 0 | 0 | 0/0 | — | +0.000 | 0.000 | 0 | 0 | — / — / — | 1.88 | 312.9 | 0 |
| marche_sans_opportunite | nouveau | 0 | 0 | 0 | 0 | 0/0 | — | +0.000 | 0.000 | 0 | 0 | 1.95 / 4.80 / 6.11 | 35.4 | 349.8 | 0 |

# PATCH 23 — scénarios du moteur complet (données SYNTHÉTIQUES)

Mécanique seulement : aucun résultat ci-dessous n'est une preuve de rentabilité.

| Scénario | Moteur | Achats | Ventes | Doublons | Renforts | Opport. manquées | Délai détection (s) | Net (€) | Perte max (€) | Faux signaux | Ventes prématurées | Latence p50/p95/p99 (ms) | CPU (s) | RSS (Mo) | Erreurs |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| chute_puis_rebond | ancien | 1 | 0 | 0 | 0 | 1/1 | — | -0.023 | 0.028 | 0 | 0 | — / — / — | 2.39 | 197.5 | 0 |
| chute_puis_rebond | nouveau | 3 | 0 | 0 | 2 | 0/1 | 560 | +0.814 | 0.011 | 0 | 0 | 1.09 / 4.06 / 5.85 | 39.81 | 197.4 | 0 |
| fausse_reprise_puis_chute | ancien | 0 | 0 | 0 | 0 | 0/0 | — | +0.000 | 0.000 | 0 | 0 | — / — / — | 1.87 | 197.4 | 0 |
| fausse_reprise_puis_chute | nouveau | 1 | 1 | 0 | 0 | 0/0 | — | -0.347 | 0.347 | 1 | 0 | 2.19 / 4.63 / 5.39 | 41.39 | 197.6 | 0 |
| hausse_rapide_quelques_secondes | ancien | 1 | 0 | 0 | 0 | 1/1 | — | -0.023 | 0.028 | 0 | 0 | — / — / — | 2.14 | 197.5 | 0 |
| hausse_rapide_quelques_secondes | nouveau | 3 | 0 | 0 | 2 | 0/1 | 3 | +0.133 | 0.064 | 0 | 0 | 1.14 / 4.68 / 5.72 | 41.64 | 197.4 | 0 |
| cassure_de_resistance | ancien | 1 | 0 | 0 | 0 | 1/1 | — | -0.068 | 0.094 | 0 | 0 | — / — / — | 2.29 | 197.6 | 0 |
| cassure_de_resistance | nouveau | 3 | 0 | 0 | 2 | 0/1 | 100 | +0.261 | 0.248 | 0 | 0 | 1.08 / 4.79 / 7.24 | 37.02 | 197.5 | 0 |
| longue_tendance_haussiere | ancien | 3 | 0 | 0 | 2 | 1/1 | — | +0.703 | 0.026 | 0 | 0 | — / — / — | 2.37 | 197.6 | 0 |
| longue_tendance_haussiere | nouveau | 3 | 0 | 0 | 2 | 0/1 | 571 | +2.221 | 0.021 | 0 | 0 | 0.99 / 4.19 / 6.43 | 35.05 | 197.6 | 0 |
| retournement_baissier_brutal | ancien | 0 | 0 | 0 | 0 | 1/1 | — | +0.000 | 0.000 | 0 | 0 | — / — / — | 1.95 | 197.6 | 0 |
| retournement_baissier_brutal | nouveau | 3 | 1 | 0 | 2 | 0/1 | 139 | -1.341 | 1.920 | 1 | 0 | 1.81 / 4.44 / 6.05 | 36.36 | 197.5 | 0 |
| opportunites_a_des_heures_differentes | ancien | 3 | 0 | 0 | 0 | 2/3 | 480 | -0.070 | 0.083 | 0 | 0 | — / — / — | 2.84 | 218.8 | 0 |
| opportunites_a_des_heures_differentes | nouveau | 8 | 0 | 0 | 5 | 0/3 | 42, 11, 12 | +0.864 | 0.065 | 0 | 0 | 1.30 / 2.98 / 3.78 | 31.81 | 218.9 | 0 |
| interruption_websocket | ancien | 1 | 0 | 0 | 0 | 1/1 | — | -0.023 | 0.028 | 0 | 0 | — / — / — | 2.31 | 197.5 | 0 |
| interruption_websocket | nouveau | 1 | 0 | 0 | 0 | 0/1 | 180 | -0.022 | 0.029 | 0 | 0 | 1.13 / 4.83 / 7.64 | 32.68 | 197.6 | 0 |
| volatilite_extreme | ancien | 18 | 10 | 0 | 17 | 0/0 | — | -5.110 | 5.414 | 10 | 10 | — / — / — | 2.25 | 197.2 | 0 |
| volatilite_extreme | nouveau | 36 | 21 | 0 | 35 | 0/0 | — | -11.178 | 13.817 | 21 | 21 | 1.02 / 4.17 / 5.89 | 36.31 | 197.6 | 0 |
| marche_sans_opportunite | ancien | 0 | 0 | 0 | 0 | 0/0 | — | +0.000 | 0.000 | 0 | 0 | — / — / — | 1.84 | 197.5 | 0 |
| marche_sans_opportunite | nouveau | 0 | 0 | 0 | 0 | 0/0 | — | +0.000 | 0.000 | 0 | 0 | 1.63 / 4.43 / 5.15 | 36.51 | 197.4 | 0 |

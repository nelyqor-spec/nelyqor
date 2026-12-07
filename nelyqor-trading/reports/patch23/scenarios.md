# PATCH 23 — scénarios du moteur complet (données SYNTHÉTIQUES)

Mécanique seulement : aucun résultat ci-dessous n'est une preuve de rentabilité.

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

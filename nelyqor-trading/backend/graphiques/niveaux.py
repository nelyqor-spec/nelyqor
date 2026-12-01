"""PATCH 15b — supports et résistances calculés sur les bougies AFFICHÉES (aucune donnée extérieure).

Méthode (décrite à l'utilisateur) : pivots locaux (plus haut / plus bas dominant `k` bougies de chaque côté), regroupés
lorsque leurs prix diffèrent de moins de `tolerance` ; un niveau est d'autant plus fort qu'il a été touché souvent.
Ce sont des zones observées dans le passé, PAS des prévisions.
"""
from __future__ import annotations

from typing import Any


def supports_resistances(bougies: list[list[float]], k: int = 5, tolerance: float = 0.012,
                         max_niveaux: int = 3) -> dict[str, Any]:
    n = len(bougies)
    if n < 2 * k + 1:
        return {"supports": [], "resistances": [], "methode": "historique trop court"}
    hauts = [b[2] for b in bougies]
    bas = [b[3] for b in bougies]
    pivots: list[tuple[float, int]] = []
    for i in range(k, n - k):
        fen_h, fen_b = hauts[i - k:i + k + 1], bas[i - k:i + k + 1]
        if hauts[i] == max(fen_h):
            pivots.append((hauts[i], i))
        if bas[i] == min(fen_b):
            pivots.append((bas[i], i))
    groupes: list[dict[str, Any]] = []
    for prix, i in sorted(pivots):
        g = groupes[-1] if groupes else None
        if g and prix <= g["prix_min"] * (1 + tolerance):
            g["prix"].append(prix)
            g["touches"] += 1
            g["dernier"] = max(g["dernier"], i)
        else:
            groupes.append({"prix": [prix], "prix_min": prix, "touches": 1, "dernier": i})
    dernier = bougies[-1][4]
    niveaux = [{"prix": sum(g["prix"]) / len(g["prix"]), "touches": g["touches"],
                "derniere_touche_ms": int(bougies[g["dernier"]][0])} for g in groupes if g["touches"] >= 2]
    sup = sorted((x for x in niveaux if x["prix"] < dernier), key=lambda x: (-x["touches"], dernier - x["prix"]))
    res = sorted((x for x in niveaux if x["prix"] > dernier), key=lambda x: (-x["touches"], x["prix"] - dernier))
    return {"supports": sorted(sup[:max_niveaux], key=lambda x: -x["prix"]),
            "resistances": sorted(res[:max_niveaux], key=lambda x: x["prix"]),
            "methode": f"pivots ±{k} bougies regroupés à {tolerance:.1%} près, au moins 2 contacts, "
                       "sur les bougies affichées ; zones passées, pas des prévisions"}

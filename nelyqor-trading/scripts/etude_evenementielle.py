"""PATCH 14 — étude historique de la stratégie ÉVÉNEMENTIELLE sur les NOUVELLES cotations de Bitvavo (bougies 1 min
RÉELLES publiques, aucune clé, aucun ordre, aucune base de production).

Ce qui est testable sur l'historique public : la version « minute » des règles (élan 1 min, accélération, afflux de
VOLUME par rapport à la normale, hausse déjà épuisée, stop initial, stop suiveur, vente partielle, durée maximale).
Ce qui NE l'est PAS : pression acheteuse, déséquilibre du carnet, profondeur à la seconde (Bitvavo ne publie pas
l'historique du carnet ni le côté des transactions agrégé par bougie). Ces filtres supplémentaires ne peuvent donc
qu'être évalués en simulation prospective (mode observation du moteur).

Sans anticipation : décision sur la bougie CLÔTURÉE t, exécution à l'ouverture de t+1 avec glissement ; stop testé sur
le plus bas de la bougie (exécution au stop ou à l'ouverture si elle est déjà dessous, moins le glissement) ; frais
0,25 % par ordre. Fenêtre : 72 h après la première bougie de chaque marché. Échantillon séparé chronologiquement
(première moitié des cotations / seconde moitié) ; critère FIXÉ AVANT les résultats : >= 30 opérations au total,
borne basse de l'IC à 95 % du rendement moyen > 0, facteur de profit >= 1,2 dans CHAQUE moitié.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import math
import random
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

FRAIS, GLISS = 0.0025, 0.005
R = {"var_1m_min": 0.015, "vol_mult": 3.0, "var_5m_max": 0.25, "stop": 0.03, "suiveur": 0.015, "partiel": 0.04,
     "duree_max_min": 120, "attente_min": 15}


def simuler(b: list[list[float]]) -> list[dict[str, Any]]:
    """b : bougies 1 min [t, o, h, l, c, v] triées. Renvoie les opérations (rendement net, frais et glissement)."""
    ops: list[dict[str, Any]] = []
    pos: dict[str, Any] | None = None
    pause_jusqu = -1
    for i in range(31, len(b) - 1):
        t, o, h, lo, c, v = b[i]
        if pos is not None:
            pos["pic"] = max(pos["pic"], h)
            if pos["pic"] > pos["e"] * (1 + R["suiveur"]):
                pos["stop"] = max(pos["stop"], pos["pic"] * (1 - R["suiveur"]))
            if not pos["partiel"] and h >= pos["e"] * (1 + R["partiel"]):
                pos["recu"] += 0.5 * pos["e"] * (1 + R["partiel"]) * (1 - GLISS) * (1 - FRAIS)
                pos["q"], pos["partiel"] = 0.5, True
                pos["stop"] = max(pos["stop"], pos["e"] * (1 + 2 * FRAIS))
            sortie = None
            if lo <= pos["stop"]:
                sortie = min(o, pos["stop"]) * (1 - GLISS)
            elif i - pos["i"] >= R["duree_max_min"]:
                sortie = b[i + 1][1] * (1 - GLISS)
            if sortie is not None:
                net = (pos["recu"] + pos["q"] * sortie * (1 - FRAIS)) / (pos["e"] * (1 + FRAIS)) - 1
                ops.append({"t": pos["t"], "net": net, "duree_min": i - pos["i"]})
                pos, pause_jusqu = None, i + R["attente_min"]
            continue
        if i < pause_jusqu:
            continue
        r1 = c / b[i - 1][4] - 1
        r5 = c / b[i - 5][4] - 1
        vols = sorted(x[5] for x in b[i - 30:i])
        med = vols[len(vols) // 2] or 1e-12
        if r1 >= R["var_1m_min"] and r1 > r5 / 5 and v >= R["vol_mult"] * med and r5 <= R["var_5m_max"]:
            e = b[i + 1][1] * (1 + GLISS)          # bougie suivante : aucune anticipation
            pos = {"e": e, "stop": e * (1 - R["stop"]), "pic": e, "partiel": False, "q": 1.0, "recu": 0.0, "i": i + 1,
                   "t": b[i + 1][0]}
    return ops


def stats(net: list[float]) -> dict[str, Any]:
    if not net:
        return {"operations": 0}
    g, p = sum(x for x in net if x > 0), -sum(x for x in net if x < 0)
    random.seed(7)
    moy = [sum(random.choices(net, k=len(net))) / len(net) for _ in range(2000)]
    moy.sort()
    return {"operations": len(net), "gagnantes": sum(1 for x in net if x > 0), "moyenne_nette": sum(net) / len(net),
            "ic95": [moy[50], moy[1949]], "facteur_profit": (g / p) if p > 0 else math.inf, "pire": min(net),
            "meilleure": max(net)}


async def telecharger(jours_max: int) -> dict[str, list[list[float]]]:
    from backend.market_data.bitvavo_rest import BitvavoREST
    rest = BitvavoREST()
    out: dict[str, list[list[float]]] = {}
    try:
        marches = [m["market"] for m in await rest.markets() if str(m["market"]).endswith("-EUR")]
        import time
        now = int(time.time() * 1000)
        from backend.market_data.bitvavo_rest import BitvavoError
        for m in marches:
            try:
                jours = await rest.candles(m, "1d", limit=1000)
            except BitvavoError:
                continue                              # marché retiré de la cote ou invalide : ignoré
            if not jours:
                continue
            debut = min(int(r[0]) for r in jours)
            if now - debut > jours_max * 86_400_000 or now - debut < 4 * 86_400_000:
                continue                              # cotations des `jours_max` derniers jours, 72 h complètes
            bougies: list[list[float]] = []
            for k in range(5):                        # 72 h = 4 320 minutes : 5 requêtes de 1 000 au plus
                s = debut + k * 1000 * 60_000
                e = min(debut + 72 * 3_600_000, s + 1000 * 60_000)
                if s >= e:
                    break
                try:
                    rows = await rest.candles(m, "1m", limit=1000, start=s, end=e)
                except BitvavoError:
                    rows = []
                bougies += [[float(x) for x in r[:6]] for r in rows]
                await asyncio.sleep(0.1)
            uniq = {int(r[0]): r for r in bougies}
            out[m] = [uniq[t] for t in sorted(uniq)]
            await asyncio.sleep(0.1)
    finally:
        await rest.client.aclose()
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--jours", type=int, default=540)
    ap.add_argument("--out", default="reports/etude_evenementielle.json")
    a = ap.parse_args()
    data = asyncio.run(telecharger(a.jours))
    par = {m: simuler(b) for m, b in data.items() if len(b) > 60}
    ordre = sorted(par, key=lambda m: data[m][0][0])
    moitie = len(ordre) // 2
    g1 = [o["net"] for m in ordre[:moitie] for o in par[m]]
    g2 = [o["net"] for m in ordre[moitie:] for o in par[m]]
    tout = g1 + g2
    s1, s2, st = stats(g1), stats(g2), stats(tout)
    valide = (st.get("operations", 0) >= 30 and st["ic95"][0] > 0
              and all(x.get("operations", 0) > 0 and x["facteur_profit"] >= 1.2 for x in (s1, s2)))
    rapport = {"marches": len(par), "cotations": [(m, data[m][0][0], len(par[m])) for m in ordre],
               "premiere_moitie": s1, "seconde_moitie": s2, "total": st, "valide": valide,
               "limites": "version minute des règles ; pression, carnet et profondeur non testables sur l'historique public"}
    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    Path(a.out).write_text(json.dumps(rapport, indent=1, default=str))
    print(json.dumps({k: rapport[k] for k in ("marches", "premiere_moitie", "seconde_moitie", "total", "valide")},
                     indent=1, default=str))
    print("VERDICT :", "VALIDÉE (critère fixé à l'avance)" if valide else "NON VALIDÉE")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

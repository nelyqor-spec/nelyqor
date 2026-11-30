"""Correction complémentaire du PATCH 14 — comparaison EN PARALLÈLE des sorties actuelles et des sorties dynamiques,
sur les MÊMES entrées et les MÊMES transactions publiques réelles de Bitvavo agrégées à la seconde (aucune clé, aucun
ordre). Entrées : les trois méthodes d'anticipation + des entrées ALÉATOIRES (graine fixe), pour juger les sorties
indépendamment de la qualité des entrées.

Sorties actuelles : stop initial / suiveur / moitié à +4 % / 2 h (backend/strategies/anticipation.PositionVirt).
Sorties dynamiques : les MÊMES protections (jamais abaissées) + backend/execution/sortie_dynamique, exécutées à la
première transaction >= 2 s après la décision, frais 0,25 % et glissement 0,5 % par ordre. Carnet historique
indisponible : le critère « carnet » et le support d'une heure ne sont pas évalués ici (observation prospective).
Étude 60 % / inédites 40 % (chronologique) ; aucun ajustement des règles.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import random
import sys
import time
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import numpy as np  # noqa: E402
from etude_anticipation import HEURE, transactions_heure  # noqa: E402
from etude_evenementielle import stats  # noqa: E402

from backend.execution.sortie_dynamique import Mesures, SuiviDynamique  # noqa: E402
from backend.strategies.anticipation import (  # noqa: E402
    FRAIS,
    GLISS,
    HISTO_S,
    LATENCE_S,
    PAUSE_S,
    PositionVirt,
    ajouter,
    caracteristiques,
    grille,
    signaux,
)


def _tendance(px: np.ndarray, j: int, abs_s: int, n_min: int) -> str:
    pas = n_min * 60
    b = (abs_s // pas) * pas - abs_s + j - 1          # dernière seconde de la dernière bougie CLÔTURÉE
    a = b - 5 * pas
    if a < 0:
        return "indéterminée"
    pente = (px[b] - px[a]) / px[a]
    return "haussière" if pente > 0.002 else "baissière" if pente < -0.002 else "plate"


def rejouer(g: dict[str, np.ndarray], f: dict[str, np.ndarray], k: int, sigma: float, debut_s: int,
            dynamique: bool) -> dict[str, Any] | None:
    n, avec = len(g["px"]), g["nb"] > 0
    pos = PositionVirt.ouvrir("x", "x", float(g["ouv"][k]), sigma, debut_s + k)
    suivi = SuiviDynamique(pos.e, pos.stop)
    ordres, attente, raison_dyn = 2, None, None   # attente : (seconde d'exécution, part à vendre)
    for j in range(k + 1, n):
        if not avec[j]:
            continue
        if attente is not None and j >= attente[0]:
            part = attente[1]
            px = g["ouv"][j] * (1 - GLISS)
            if part >= 1:
                return {"net": pos.net(px), "fin": j, "ordres": ordres, "raison": raison_dyn, "dyn": True, "sortie": px}
            pos.recu += pos.q * part * px * (1 - FRAIS)
            pos.q *= 1 - part
            ordres += 1
            attente = None
        partiel_avant = pos.partiel
        fin = pos.seconde(debut_s + j, g["ouv"][j], g["haut"][j], g["bas"][j], g["px"][j])
        if pos.partiel and not partiel_avant:
            ordres += 1
        if fin is not None:
            return {"net": pos.net(fin[0]), "fin": j, "ordres": ordres, "raison": fin[1], "dyn": False, "sortie": fin[0]}
        if dynamique and attente is None:
            abs_s = debut_s + j
            m = Mesures(prix=float(g["px"][j]), pression=_nan(f["pression"][j]), r10=_nan(f["r10"][j]),
                        r60=_nan(f["r60"][j]), r300=_nan(f["r300"][j]), sigma=_nan(f["sigma"][j]),
                        tendances={"3m": _tendance(g["px"], j, abs_s, 3), "5m": _tendance(g["px"], j, abs_s, 5)})
            suivi.stop = max(suivi.stop, pos.stop)
            d = suivi.evaluer(m, valeur_eur=100.0 * pos.q, minimum_eur=5.0)
            pos.stop = max(pos.stop, d.stop)                    # protections : jamais abaissées
            if d.action in ("vendre", "reduire"):
                attente, raison_dyn = (j + LATENCE_S, 1.0 if d.action == "vendre" else 0.5), d.raisons[0]
    return None


def _nan(x: float) -> float | None:
    return None if x != x else float(x)


def comparer(g: dict[str, np.ndarray], f: dict[str, np.ndarray], entrees: dict[str, np.ndarray], marche: str,
             debut_s: int) -> list[dict[str, Any]]:
    out = []
    n, avec = len(g["px"]), g["nb"] > 0
    for meth, sig in entrees.items():
        i = HISTO_S
        while True:
            c = np.flatnonzero(sig[i:])
            if not len(c):
                break
            i += int(c[0])
            k = i + LATENCE_S
            while k < n and not avec[k]:
                k += 1
            if k >= n - 1:
                break
            s = float(f["sigma"][i])
            a, d = rejouer(g, f, k, s, debut_s, False), rejouer(g, f, k, s, debut_s, True)
            if a is None or d is None:
                break
            hmax = np.nanmax(g["haut"][k:a["fin"] + 1]) / (g["ouv"][k] * (1 + GLISS)) - 1
            apres = g["haut"][d["fin"] + 1:d["fin"] + 3601]
            out.append({"t": (debut_s + k) * 1000, "marche": marche, "methode": meth, "net_actuel": a["net"],
                        "net_dyn": d["net"], "ordres_actuel": a["ordres"], "ordres_dyn": d["ordres"],
                        "anticipee": d["dyn"], "gain_max": float(hmax),
                        "prematuree": bool(d["dyn"] and d["net"] < a["net"] and len(apres) and np.nanmax(apres) >= d["sortie"] * 1.03),
                        "raison_dyn": d["raison"]})
            i = a["fin"] + PAUSE_S
            if i >= n:
                break
    return out


def resume(ops: list[dict[str, Any]]) -> dict[str, Any]:
    if not ops:
        return {"operations": 0}
    n = len(ops)
    a, d = [o["net_actuel"] for o in ops], [o["net_dyn"] for o in ops]
    diff = [y - x for x, y in zip(a, d, strict=True)]
    gagnantes = [o for o in ops if o["gain_max"] >= 0.02]
    sa, sd = stats(a), stats(d)
    return {"operations": n, "actuel": {k: sa[k] for k in ("moyenne_nette", "ic95", "facteur_profit", "gagnantes")},
            "dynamique": {k: sd[k] for k in ("moyenne_nette", "ic95", "facteur_profit", "gagnantes")},
            "difference_moyenne": stats(diff)["moyenne_nette"], "difference_ic95": stats(diff)["ic95"],
            "sorties_anticipees": round(sum(o["anticipee"] for o in ops) / n, 3),
            "ventes_prematurees": round(sum(o["prematuree"] for o in ops) / n, 3),
            "pertes_evitees": round(sum(max(0.0, y - x) for x, y in zip(a, d, strict=True) if x < 0) / n, 5),
            "gains_abandonnes": round(sum(max(0.0, x - y) for x, y in zip(a, d, strict=True)) / n, 5),
            "benefices_preserves_si_gain_2pct": (round(sum(o["net_dyn"] for o in gagnantes) / len(gagnantes), 5),
                                                 round(sum(o["net_actuel"] for o in gagnantes) / len(gagnantes), 5))
            if gagnantes else None,
            "frais_supplementaires": round(sum((o["ordres_dyn"] - o["ordres_actuel"]) for o in ops) / n * FRAIS, 6)}


async def etudier(jours_max: int, heures: int, requetes: int) -> tuple[list[dict[str, Any]], list[tuple[int, str]]]:
    from backend.market_data.bitvavo_rest import BitvavoError, BitvavoREST
    rest = BitvavoREST()
    ops: list[dict[str, Any]] = []
    vus: list[tuple[int, str]] = []
    rnd = random.Random(11)
    try:
        now = int(time.time() * 1000)
        for m in [x["market"] for x in await rest.markets() if str(x["market"]).endswith("-EUR")]:
            try:
                jours = await rest.candles(m, "1d", limit=1000)
            except BitvavoError:
                continue
            if not jours:
                continue
            debut = min(int(r[0]) for r in jours)
            if now - debut > jours_max * 86_400_000 or now - debut < 4 * 86_400_000:
                continue
            budget, secs, h = [requetes], [], debut
            while h < debut + heures * HEURE:
                tr = await transactions_heure(rest, m, h, budget)
                if tr is None:
                    break
                for r in sorted(tr, key=lambda x: (int(x["timestamp"]), str(x["id"]))):
                    ajouter(secs, int(r["timestamp"]), float(r["price"]), float(r["amount"]), r.get("side"))
                h += HEURE
            if not secs or h == debut:
                continue
            d0 = int(secs[0][0])
            g = grille(secs, d0, (h // 1000) - 1)
            f = caracteristiques(g)
            ent = signaux(g, f)
            al = np.zeros(len(g["px"]), dtype=bool)
            ok = np.flatnonzero((f["n30"] >= 5) & ~np.isnan(f["sigma"]))
            if len(ok):
                al[rnd.sample(list(ok), min(len(ok), 40))] = True
            ent["aleatoire"] = al
            ops += comparer(g, f, ent, m, d0)
            vus.append((debut, m))
            print(f"{m}: {(h - debut) // HEURE} h", flush=True)
    finally:
        await rest.client.aclose()
    return ops, vus


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--jours", type=int, default=540)
    ap.add_argument("--heures", type=int, default=72)
    ap.add_argument("--requetes", type=int, default=50)
    ap.add_argument("--out", default="reports/etude_sorties_dynamiques.json")
    a = ap.parse_args()
    ops, vus = asyncio.run(etudier(a.jours, a.heures, a.requetes))
    vus.sort()
    coupe = int(len(vus) * 0.6)
    groupes = {"etude": {m for _, m in vus[:coupe]}, "inedites": {m for _, m in vus[coupe:]}}
    meths = sorted({o["methode"] for o in ops})
    res = {meth: {gr: resume([o for o in ops if o["methode"] == meth and o["marche"] in ms]) for gr, ms in groupes.items()}
           for meth in [*meths, "toutes"] if meth}
    for gr, ms in groupes.items():
        res["toutes"][gr] = resume([o for o in ops if o["marche"] in ms])
    raisons: dict[str, int] = {}
    for o in ops:
        if o["anticipee"]:
            raisons[o["raison_dyn"]] = raisons.get(o["raison_dyn"], 0) + 1
    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    Path(a.out).write_text(json.dumps({"cotations": len(vus), "resultats": res, "raisons_sorties_dynamiques": raisons},
                                      indent=1, default=str))
    print("cotations", len(vus))
    for k, v in res.items():
        for gr in ("etude", "inedites"):
            x = v[gr]
            if not x.get("operations"):
                continue
            print(f"{k:14} {gr:8} n={x['operations']:5} actuel={x['actuel']['moyenne_nette']:+.4f} PF={x['actuel']['facteur_profit']:.2f} "
                  f"dyn={x['dynamique']['moyenne_nette']:+.4f} PF={x['dynamique']['facteur_profit']:.2f} "
                  f"diff={x['difference_moyenne']:+.4f} ic=[{x['difference_ic95'][0]:+.4f},{x['difference_ic95'][1]:+.4f}] "
                  f"anticip={x['sorties_anticipees']} prem={x['ventes_prematurees']} evitees={x['pertes_evitees']} "
                  f"abandon={x['gains_abandonnes']} preserves={x['benefices_preserves_si_gain_2pct']} frais+={x['frais_supplementaires']}")
    print("raisons", raisons)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

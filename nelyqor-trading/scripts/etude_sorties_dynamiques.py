"""Correction complémentaire du PATCH 14 — comparaison EN PARALLÈLE des sorties actuelles et des sorties dynamiques,
sur les MÊMES entrées et les MÊMES transactions publiques réelles de Bitvavo agrégées à la seconde (aucune clé, aucun
ordre). Entrées : les trois méthodes d'anticipation + des entrées ALÉATOIRES (graine fixe), pour juger les sorties
indépendamment de la qualité des entrées.

Sorties actuelles : stop initial / suiveur / moitié à +4 % / 2 h (backend/strategies/anticipation.PositionVirt).
Sorties dynamiques : les MÊMES protections (jamais abaissées) + backend/execution/sortie_dynamique, exécutées à la
première transaction >= 2 s après la décision, frais 0,25 % et glissement 0,5 % par ordre. Carnet historique
indisponible : le critère « carnet » et le support d'une heure ne sont pas évalués ici (observation prospective).
Troisième configuration (complément) : sorties dynamiques + RÉINVESTISSEMENT (Rachat : stabilisation, retour
des acheteurs, reprise, prix de rachat < prix de vente − frais et glissement ; au plus 2 cycles).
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

from backend.execution.sortie_dynamique import (  # noqa: E402
    CYCLES_MAX,
    FENETRE_RACHAT_S,
    HORIZONS_S,
    Mesures,
    Rachat,
    SuiviDynamique,
)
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


CONFIGS = ("actuel", "dynamique", "dynamique+rachat")


def _mesures(g: dict[str, np.ndarray], f: dict[str, np.ndarray], j: int, debut_s: int) -> Mesures:
    abs_s = debut_s + j
    return Mesures(prix=float(g["px"][j]), pression=_nan(f["pression"][j]), r10=_nan(f["r10"][j]), r60=_nan(f["r60"][j]),
                   r300=_nan(f["r300"][j]), sigma=_nan(f["sigma"][j]),
                   tendances={"3m": _tendance(g["px"], j, abs_s, 3), "5m": _tendance(g["px"], j, abs_s, 5)})


def rejouer(g: dict[str, np.ndarray], f: dict[str, np.ndarray], k: int, sigma: float, debut_s: int,
            mode: str) -> dict[str, Any] | None:
    """Une entrée rejouée selon une configuration. Les protections actuelles s'appliquent TOUJOURS (jamais abaissées)."""
    n, avec = len(g["px"]), g["nb"] > 0
    mult, ordres, cycles, erreurs, vente1, t_ent, sig, fin_j = 1.0, 0, 0, 0, None, k, sigma, k
    while True:
        pos = PositionVirt.ouvrir("x", "x", float(g["ouv"][t_ent]), sig, debut_s + t_ent)
        suivi = SuiviDynamique(pos.e, pos.stop)
        ordres += 1
        attente, leg = None, None
        for j in range(t_ent + 1, n):
            if not avec[j]:
                continue
            if attente is not None and j >= attente[0]:
                px = g["ouv"][j] * (1 - GLISS)
                ordres += 1
                if attente[1] >= 1:
                    leg = (pos.net(px), j, True)
                    break
                pos.recu += pos.q * attente[1] * px * (1 - FRAIS)
                pos.q *= 1 - attente[1]
                attente = None
            partiel_avant = pos.partiel
            fin = pos.seconde(debut_s + j, g["ouv"][j], g["haut"][j], g["bas"][j], g["px"][j])
            if pos.partiel and not partiel_avant:
                ordres += 1
            if fin is not None:
                ordres += 1
                leg = (pos.net(fin[0]), j, False)
                break
            if mode != "actuel" and attente is None:
                suivi.stop = max(suivi.stop, pos.stop)
                d = suivi.evaluer(_mesures(g, f, j, debut_s), valeur_eur=100.0 * pos.q, minimum_eur=5.0)
                pos.stop = max(pos.stop, d.stop)
                if d.action in ("vendre", "reduire"):
                    attente = (j + LATENCE_S, 1.0 if d.action == "vendre" else 0.5)
        if leg is None:
            if cycles == 0:
                return None
            leg = (pos.net(float(g["px"][-1]) * (1 - GLISS)), n - 1, False)   # fin des données : clôture au dernier prix
        net, fin_j, dyn = leg
        if cycles > 0 and net < 0:
            erreurs += 1
        mult *= 1 + net
        if dyn and vente1 is None:
            vente1 = (fin_j, float(g["ouv"][fin_j]))
        if not (mode == "dynamique+rachat" and dyn and cycles < CYCLES_MAX):
            break
        r = Rachat(float(g["ouv"][fin_j]), debut_s + fin_j)
        achat = next((jj for jj in range(fin_j + 1, min(n, fin_j + FENETRE_RACHAT_S))
                      if avec[jj] and r.evaluer(_mesures(g, f, jj, debut_s), debut_s + jj)[0]), None)
        if achat is None:
            break
        kk = achat + LATENCE_S
        while kk < n and not avec[kk]:
            kk += 1
        if kk >= n - 1:
            break
        cycles, t_ent, sig = cycles + 1, kk, _nan(f["sigma"][achat]) or sigma
    return {"net": mult - 1, "fin": fin_j, "ordres": ordres, "rachats": cycles, "erreurs_rachat": erreurs, "vente1": vente1}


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
            r = {cfg: rejouer(g, f, k, s, debut_s, cfg) for cfg in CONFIGS}
            if any(v is None for v in r.values()):
                break
            a = r["actuel"]
            o: dict[str, Any] = {"t": (debut_s + k) * 1000, "marche": marche, "methode": meth,
                                 "gain_max": float(np.nanmax(g["haut"][k:a["fin"] + 1]) / (g["ouv"][k] * (1 + GLISS)) - 1)}
            for cfg, v in r.items():
                o[cfg] = {"net": v["net"], "ordres": v["ordres"], "rachats": v["rachats"], "erreurs_rachat": v["erreurs_rachat"]}
            v1 = r["dynamique"]["vente1"]
            if v1 is not None:                      # apprentissage : évolution du cours après la vente dynamique
                j, pv = v1
                o["evolution"] = {str(h): (float(g["px"][j + h]) / pv - 1) if j + h < n else None for h in HORIZONS_S}
            out.append(o)
            i = a["fin"] + PAUSE_S
            if i >= n:
                break
    return out


def resume(ops: list[dict[str, Any]]) -> dict[str, Any]:
    if not ops:
        return {"operations": 0}
    n = len(ops)
    out: dict[str, Any] = {"operations": n}
    gagn = [o for o in ops if o["gain_max"] >= 0.02]
    for cfg in CONFIGS:
        net = [o[cfg]["net"] for o in ops]
        st = stats(net)
        cum = pic = dd = 0.0
        for o in sorted(ops, key=lambda x: x["t"]):
            cum += o[cfg]["net"]
            pic = max(pic, cum)
            dd = min(dd, cum - pic)
        diff = stats([o[cfg]["net"] - o["actuel"]["net"] for o in ops])
        rach = sum(o[cfg]["rachats"] for o in ops)
        out[cfg] = {"moyenne_nette": st["moyenne_nette"], "ic95": st["ic95"], "facteur_profit": st["facteur_profit"],
                    "gagnantes": st["gagnantes"], "perte_max_cumulee": round(dd, 4),
                    "ecart_vs_actuel": diff["moyenne_nette"], "ecart_ic95": diff["ic95"],
                    "benefices_preserves_si_gain_2pct": round(sum(o[cfg]["net"] for o in gagn) / len(gagn), 5) if gagn else None,
                    "frais_supplementaires": round(sum(o[cfg]["ordres"] - o["actuel"]["ordres"] for o in ops) / n * FRAIS, 6),
                    "rachats": rach, "erreurs_rachat": round(sum(o[cfg]["erreurs_rachat"] for o in ops) / rach, 3) if rach else None}
    ev = [o["evolution"] for o in ops if "evolution" in o]
    h1 = [e["3600"] for e in ev if e["3600"] is not None]
    out["ventes_dynamiques"] = {"part": round(len(ev) / n, 3), "pertes_evitees_1h": round(sum(max(0.0, -x) for x in h1) / len(h1), 5) if h1 else None,
                                "benefices_manques_1h": round(sum(max(0.0, x) for x in h1) / len(h1), 5) if h1 else None,
                                "faux_signaux": round(sum(x >= 0.02 for x in h1) / len(h1), 3) if h1 else None,
                                "evolution_moyenne": {str(h): (round(sum(x for x in v) / len(v), 5) if v else None)
                                                      for h in HORIZONS_S for v in [[e[str(h)] for e in ev if e[str(h)] is not None]]}}
    return out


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
    res = {meth: {gr: resume([o for o in ops if (meth == "toutes" or o["methode"] == meth) and o["marche"] in ms])
                  for gr, ms in groupes.items()} for meth in [*meths, "toutes"]}
    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    Path(a.out).write_text(json.dumps({"cotations": len(vus), "resultats": res}, indent=1, default=str))
    print("cotations", len(vus))
    for k, v in res.items():
        for gr in ("etude", "inedites"):
            x = v[gr]
            if not x.get("operations"):
                continue
            print(f"{k:13} {gr:8} n={x['operations']:5} ventes_dyn={x['ventes_dynamiques']}")
            for cfg in CONFIGS:
                c = x[cfg]
                print(f"   {cfg:17} moy={c['moyenne_nette']:+.4f} ic=[{c['ic95'][0]:+.4f},{c['ic95'][1]:+.4f}] "
                      f"PF={c['facteur_profit']:.2f} gagn={c['gagnantes']} dd={c['perte_max_cumulee']} "
                      f"ecart={c['ecart_vs_actuel']:+.4f} [{c['ecart_ic95'][0]:+.4f},{c['ecart_ic95'][1]:+.4f}] "
                      f"preserves={c['benefices_preserves_si_gain_2pct']} frais+={c['frais_supplementaires']} "
                      f"rachats={c['rachats']} erreurs={c['erreurs_rachat']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

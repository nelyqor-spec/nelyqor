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


# ------------------------------------------------------------------ correction du PATCH 14 : étude comparative
VARIANTES = ("base", "atr", "atr+mtf")   # FIXÉES À L'AVANCE (aucune recherche de paramètres)


def agreger_n(b: list[list[float]], n: int) -> list[list[float]]:
    """Bougies de n minutes alignées UTC, à partir des minutes réelles ; période incomplète en fin : exclue."""
    if n == 1:
        return b
    g: dict[int, list[float]] = {}
    for t, o, h, lo, c, v in b:
        k = int(t) // (n * 60_000) * (n * 60_000)
        x = g.get(k)
        g[k] = [k, o, h, lo, c, v] if x is None else [k, x[1], max(x[2], h), min(x[3], lo), c, x[5] + v]
    ks = sorted(g)
    return [g[k] for k in ks[:-1]]


def _atr(b: list[list[float]], i: int, n: int = 14) -> float:
    tr = [max(b[j][2] - b[j][3], abs(b[j][2] - b[j - 1][4]), abs(b[j][3] - b[j - 1][4])) for j in range(max(1, i - n + 1), i + 1)]
    return sum(tr) / len(tr) if tr else 0.0


def simuler_v(b1: list[list[float]], n: int, variante: str) -> list[dict[str, Any]]:
    """Règles sur bougies de n minutes, SANS anticipation (signal sur bougie clôturée, entrée à l'ouverture suivante),
    seuils proportionnels à sqrt(n) (mise à l'échelle de la volatilité, pas d'ajustement aux résultats).
    Diagnostics par opération : retard d'entrée, faux signal (stop en <= 2 bougies), sortie prématurée (plus haut des
    60 min suivantes), part des frais et du glissement, retournement brutal (sortie sous le stop)."""
    b = agreger_n(b1, n)
    k = math.sqrt(n)
    seuil, haut_max = R["var_1m_min"] * k, R["var_5m_max"]
    ops: list[dict[str, Any]] = []
    pos: dict[str, Any] | None = None
    pause = -1
    attente = max(1, R["attente_min"] // n)
    duree_max = max(2, R["duree_max_min"] // n)
    for i in range(31, len(b) - 1):
        t, o, h, lo, c, v = b[i]
        if pos is not None:
            pos["pic"] = max(pos["pic"], h)
            if variante == "base":
                if pos["pic"] > pos["e"] * (1 + R["suiveur"]):
                    pos["stop"] = max(pos["stop"], pos["pic"] * (1 - R["suiveur"]))
            else:
                pos["stop"] = max(pos["stop"], pos["pic"] - 3 * pos["atr"])
            if not pos["partiel"] and h >= pos["e"] * (1 + R["partiel"] * (k if variante != "base" else 1)):
                px = pos["e"] * (1 + R["partiel"] * (k if variante != "base" else 1))
                pos["recu"] += 0.5 * px * (1 - GLISS) * (1 - FRAIS)
                pos["q"], pos["partiel"] = 0.5, True
                pos["stop"] = max(pos["stop"], pos["e"] * (1 + 2 * FRAIS))
            sortie, brutal = None, False
            if lo <= pos["stop"]:
                brutal = o < pos["stop"]
                sortie = min(o, pos["stop"]) * (1 - GLISS)
            elif i - pos["i"] >= duree_max:
                sortie = b[i + 1][1] * (1 - GLISS)
            if sortie is not None:
                net = (pos["recu"] + pos["q"] * sortie * (1 - FRAIS)) / (pos["e"] * (1 + FRAIS)) - 1
                brut = (pos["recu"] / (1 - GLISS) / (1 - FRAIS) + pos["q"] * sortie / (1 - GLISS)) / (pos["e"] / (1 + GLISS)) - 1
                apres = [x[2] for x in b1 if t < x[0] <= t + 3_600_000]
                ops.append({"t": pos["t"], "net": net, "brut": brut, "duree_min": (i - pos["i"] + 1) * n,
                            "faux": i - pos["i"] <= 1 and net < 0, "brutal": brutal,
                            "prematuree": bool(apres) and max(apres) >= sortie * 1.05,
                            "retard": pos["retard"]})
                pos, pause = None, i + attente
            continue
        if i < pause:
            continue
        r1 = c / b[i - 1][4] - 1
        r5 = c / b[i - 5][4] - 1
        vols = sorted(x[5] for x in b[i - 30:i])
        med = vols[len(vols) // 2] or 1e-12
        ok = r1 >= seuil and r1 > r5 / 5 and v >= R["vol_mult"] * med and r5 <= haut_max
        if ok and variante == "atr+mtf":
            # confirmation multi-temporelle (bougies 1 min CLÔTURÉES jusqu'à la fin de la bougie du signal) et refus
            # d'une entrée tardive (bougie du signal > 3× le seuil : mouvement déjà fait)
            fin = t + n * 60_000
            av = [x for x in b1 if x[0] < fin]
            c30 = next((x[4] for x in reversed(av) if x[0] <= fin - 30 * 60_000), None)
            c60 = next((x[4] for x in reversed(av) if x[0] <= fin - 60 * 60_000), None)
            ok = c30 is not None and c60 is not None and c > c30 > c60 * 0.995 and r1 <= 3 * seuil
        if ok:
            e = b[i + 1][1] * (1 + GLISS)
            a = _atr(b, i)
            stop = e * (1 - R["stop"]) if variante == "base" else e - max(2.5 * a, e * 0.01)
            pos = {"e": e, "stop": stop, "pic": e, "partiel": False, "q": 1.0, "recu": 0.0, "i": i + 1, "t": b[i + 1][0],
                   "atr": max(a, e * 0.004), "retard": e / o - 1}
    return ops


def resume(ops: list[dict[str, Any]], heures: float) -> dict[str, Any]:
    st = stats([o["net"] for o in ops])
    if not ops:
        return st
    cum, pic, dd = 0.0, 0.0, 0.0
    for o in sorted(ops, key=lambda x: x["t"]):
        cum += o["net"]
        pic = max(pic, cum)
        dd = min(dd, cum - pic)
    n = len(ops)
    return {**st, "opportunites_par_jour_et_cotation": round(n / max(heures / 24, 1e-9), 3),
            "duree_moyenne_min": round(sum(o["duree_min"] for o in ops) / n, 1),
            "retard_entree_moyen": round(sum(o["retard"] for o in ops) / n, 5),
            "faux_signaux": round(sum(o["faux"] for o in ops) / n, 3),
            "retournements_brutaux": round(sum(o["brutal"] for o in ops) / n, 3),
            "sorties_prematurees": round(sum(o["prematuree"] for o in ops) / n, 3),
            "cout_moyen_frais_glissement": round(sum(o["brut"] - o["net"] for o in ops) / n, 5),
            "brut_moyen": round(sum(o["brut"] for o in ops) / n, 5),
            "perte_max_cumulee": round(dd, 4)}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--jours", type=int, default=540)
    ap.add_argument("--out", default="reports/etude_evenementielle.json")
    a = ap.parse_args()
    data = asyncio.run(telecharger(a.jours))
    marches = sorted((m for m, b in data.items() if len(b) > 60), key=lambda m: data[m][0][0])
    coupe = int(len(marches) * 0.6)            # 60 % les plus anciennes : étude ; 40 % les plus récentes : INÉDITES
    groupes = {"etude": marches[:coupe], "inedites": marches[coupe:]}
    res: dict[str, Any] = {}
    for n in (1, 3, 5, 10):
        for var in VARIANTES:
            cle = f"{n}min/{var}"
            res[cle] = {}
            for g, ms in groupes.items():
                ops = [o for m in ms for o in simuler_v(data[m], n, var)]
                res[cle][g] = resume(ops, 72.0 * len(ms))
    # sélection sur l'étude SEULEMENT (meilleure borne basse de l'IC du rendement moyen, >= 30 opérations)
    cand = [(v["etude"]["ic95"][0], k) for k, v in res.items() if v["etude"].get("operations", 0) >= 30]
    choix = max(cand)[1] if cand else None
    vi = res[choix]["inedites"] if choix else {}
    valide = bool(choix) and vi.get("operations", 0) >= 30 and vi["ic95"][0] > 0 and vi["facteur_profit"] >= 1.2 \
        and res[choix]["etude"]["ic95"][0] > 0
    rapport = {"cotations": len(marches), "etude": len(groupes["etude"]), "inedites": len(groupes["inedites"]),
               "resultats": res, "choix_sur_etude": choix, "valide_sur_inedites": valide,
               "critere": "choix = meilleure borne basse IC95 sur l'étude ; validation = IC95 > 0 sur étude ET inédites, "
                          "PF >= 1,2 et >= 30 opérations sur inédites",
               "limites": "version bougies des règles ; pression, carnet et profondeur non testables sur l'historique public"}
    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    Path(a.out).write_text(json.dumps(rapport, indent=1, default=str))
    for k, v in res.items():
        for g in ("etude", "inedites"):
            x = v[g]
            print(f"{k:14} {g:8} n={x.get('operations', 0):5} moy={x.get('moyenne_nette', 0):+.4f} "
                  f"ic=[{(x.get('ic95') or [0, 0])[0]:+.4f},{(x.get('ic95') or [0, 0])[1]:+.4f}] "
                  f"PF={x.get('facteur_profit', 0):.2f} gagn={x.get('gagnantes', 0)} brut={x.get('brut_moyen', 0):+.4f} "
                  f"couts={x.get('cout_moyen_frais_glissement', 0):.4f} faux={x.get('faux_signaux', 0)} "
                  f"brutal={x.get('retournements_brutaux', 0)} prem={x.get('sorties_prematurees', 0)} "
                  f"retard={x.get('retard_entree_moyen', 0):+.4f} duree={x.get('duree_moyenne_min', 0)} "
                  f"dd={x.get('perte_max_cumulee', 0)} freq={x.get('opportunites_par_jour_et_cotation', 0)}")
    print("CHOIX (étude) :", choix, "— VALIDÉ sur inédites" if valide else "— NON VALIDÉ sur inédites")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

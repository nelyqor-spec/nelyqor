"""PATCH 14 final — étude du TRADING ADAPTATIF À COURT TERME sur des cryptomonnaies ÉTABLIES et liquides de Bitvavo
(bougies 1 min et 1 h publiques ; aucune clé, aucun ordre, aucune base de production).

Configurations comparées à capital et risque identiques (portefeuilles virtuels de 100 € et 500 €, minimum Bitvavo 5 €,
au plus 5 positions, 25 % du capital et 1 % de risque par position) :
  1. robot actuel      : stratégies du moteur (momentum, cassure, retour à la moyenne, tendance, swing, rebond) sur
                         bougies 1 h, autorisées seulement si leurs résultats passés nets sont positifs (>= 20) ;
  2. achat-conservation: répartition égale au début de la période, aucune vente ;
  3. sorties dynamiques: entrées du robot actuel + sorties dynamiques (minute) ;
  4. dynamiques+rachat : 3 + rachat après une vente dynamique (stabilisation, reprise, prix < vente − coûts) ;
  5. adaptative        : backend/strategies/adaptative.py (régime, 5 configurations d'achat, apprentissage sans
                         anticipation, sorties dynamiques, réinvestissement selon l'espérance, euros sinon).
Fenêtre : `--jours` jours de bougies 1 min ; les `--chauffe` premiers jours servent UNIQUEMENT à l'apprentissage ;
puis ÉTUDE (55 %) et INÉDITES (45 %), chronologiquement. Coûts : taker 0,25 % + demi-spread actuel + glissement par
ordre ; variante maker (0,15 %) donnée à titre de comparaison optimiste (exécution non garantie).
Biais connu : sélection des marchés sur la liquidité ACTUELLE (biais du survivant), signalé dans le rapport.
"""
from __future__ import annotations

import argparse
import asyncio
import heapq
import json
import math
import random
import sys
import time
from collections import defaultdict
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

from backend.execution.sortie_dynamique import Rachat, SuiviDynamique  # noqa: E402
from backend.strategies.adaptative import (  # noqa: E402
    FRAIS_MAKER,
    FRAIS_TAKER,
    GLISS_BASE,
    MINIMUM_EUR,
    Apprentissage,
    caracteristiques,
    configurations,
    mesures_minute,
    regime,
    trajectoire,
)

MIN, H = 60_000, 3_600_000
CONFIGS = ("robot_actuel", "achat_conservation", "sorties_dynamiques", "dynamiques_rachat", "adaptative")


# ------------------------------------------------------------------ données
async def telecharger(n_marches: int, jours: int) -> dict[str, dict[str, Any]]:
    from backend.market_data.bitvavo_rest import BitvavoError, BitvavoREST
    rest = BitvavoREST()
    out: dict[str, dict[str, Any]] = {}
    try:
        now = int(time.time() * 1000) // MIN * MIN
        vol = {x["market"]: float(x.get("volumeQuote") or 0) for x in await rest.ticker_24h() if str(x.get("market", "")).endswith("-EUR")}
        spr = {}
        for b in await rest.ticker_book():
            try:
                bid, ask = float(b["bid"]), float(b["ask"])
                spr[b["market"]] = (ask - bid) / ((ask + bid) / 2)
            except (KeyError, TypeError, ValueError, ZeroDivisionError):
                continue
        stables = {"USDC", "USDT", "EURC", "DAI", "EURS", "EURT", "PYUSD", "FDUSD", "TUSD"}
        cands = sorted((m for m in vol if vol[m] >= 1e6 and spr.get(m, 1) <= 0.0025 and m.split("-")[0] not in stables),
                       key=lambda m: -vol[m])   # cryptomonnaies volatiles seulement (les stablecoins ne se tradent pas ici)
        for m in cands:
            if len(out) >= n_marches:
                break
            try:
                d = await rest.candles(m, "1d", limit=1000)
                if not d or now - min(int(r[0]) for r in d) < 365 * 86_400_000:
                    continue                                   # historique insuffisant : marché non retenu
                m1: list[list[float]] = []
                for k in range(math.ceil(jours * 1440 / 1000)):
                    s = now - jours * 86_400_000 + k * 1000 * MIN
                    rows = await rest.candles(m, "1m", limit=1000, start=s, end=min(now, s + 1000 * MIN))
                    m1 += [[float(x) for x in r[:6]] for r in rows]
                h1: list[list[float]] = []
                for k in range(math.ceil((jours + 400) * 24 / 1000)):
                    s = now - (jours + 400) * 86_400_000 + k * 1000 * H
                    rows = await rest.candles(m, "1h", limit=1000, start=s, end=min(now, s + 1000 * H))
                    h1 += [[float(x) for x in r[:6]] for r in rows]
            except BitvavoError:
                continue
            u1, uh = {int(r[0]): r for r in m1}, {int(r[0]): r for r in h1}
            out[m] = {"m1": np.array([u1[t] for t in sorted(u1)]), "h1": np.array([uh[t] for t in sorted(uh)]),
                      "spread": spr[m], "volume_24h": vol[m]}
            print(f"{m}: {len(u1)} min, {len(uh)} h, spread {spr[m]:.4%}", flush=True)
    finally:
        await rest.client.aclose()
    return out


# ------------------------------------------------------------------ phase A : trajectoires par marché
def cout_ordre(d: dict[str, Any], vol_min_eur: float, frais: float = FRAIS_TAKER) -> float:
    return frais + d["spread"] / 2 + min(0.005, GLISS_BASE + 0.1 * 50.0 / max(vol_min_eur, 1.0))   # même modèle que couts()


def candidats_adaptatifs(m: str, a: np.ndarray, f: dict[str, np.ndarray], co: float) -> list[dict[str, Any]]:
    t, o, h, lo, c = a[:, 0], a[:, 1], a[:, 2], a[:, 3], a[:, 4]
    out, libre = [], defaultdict(int)
    for i in range(300, len(c) - 2):
        reg = regime(f, i, c[i])
        for cfg in configurations(f, i, o[i], h[i], lo[i], c[i], reg):
            if i < libre[cfg]:
                continue                                       # signaux non chevauchants : résultats indépendants
            tr = trajectoire(o, h, lo, c, f, i, co)
            if tr is None:
                continue
            libre[cfg] = tr["sortie_idx"] + 1
            out.append({"marche": m, "cle": f"{cfg}|{reg}", "configuration": cfg, "regime": reg,
                        "t_entree": int(t[i + 1]), "t_sortie": int(t[tr["sortie_idx"]]), "net": tr["net"],
                        "entree": tr["entree"], "sortie": tr["sortie"], "dist_stop": max(0.008, 2.5 * f["sigma"][i] * math.sqrt(15)),
                        "raison": tr["raison"]})
            break
    return out


def candidats_robot(m: str, d: dict[str, Any], a: np.ndarray, f: dict[str, np.ndarray], co: float,
                    params: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    """Robot actuel (stratégies du moteur sur 1 h) + variantes de sortie sur les minutes."""
    from backend.features import indicators as ind
    from backend.strategies.base import build_strategies
    hh = d["h1"]
    df = pd.DataFrame(hh[:, 1:6], columns=["open", "high", "low", "close", "volume"])
    atr = ind.atr(hh[:, 2], hh[:, 3], hh[:, 4])
    tm = a[:, 0]
    out: dict[str, list[dict[str, Any]]] = {"robot_actuel": [], "sorties_dynamiques": [], "dynamiques_rachat": []}
    for st in build_strategies(params):
        sg = st.signals(df)
        libre = 0
        for k in range(50, len(hh) - 2):
            if not sg.entry[k] or k < libre:
                continue
            e1 = hh[k + 1, 1]
            stop1 = e1 - 2.5 * atr[k] if atr[k] == atr[k] else e1 * 0.95
            sortie_k = next((j for j in range(k + 1, min(len(hh) - 1, k + 1 + sg.max_bars))
                             if hh[j, 3] <= stop1 or sg.exit[j]), min(len(hh) - 1, k + sg.max_bars))
            px = min(hh[sortie_k, 1], stop1) if hh[sortie_k, 3] <= stop1 else hh[sortie_k + 1 if sortie_k + 1 < len(hh) else sortie_k, 1]
            net1h = px * (1 - co) / (e1 * (1 + co)) - 1
            libre = sortie_k + 1
            base = {"marche": m, "cle": f"{st.name}|{m}", "configuration": st.name, "regime": None,
                    "t_signal": int(hh[k, 0] + H), "t_sortie_1h": int(hh[sortie_k, 0] + H), "net_1h": net1h,
                    "dist_stop": max(0.005, (e1 - stop1) / e1)}
            t0 = int(hh[k, 0] + H)                       # clôture de la bougie 1 h du signal
            i0 = int(np.searchsorted(tm, t0))
            if i0 >= len(tm) - 2 or tm[i0] - t0 > 5 * MIN:
                for cfg in out:                          # apprentissage d'avant la fenêtre : commun aux 3 variantes
                    out[cfg].append({**base, "apprentissage_seul": True})
                continue
            sorties_1h = {int(hh[j, 0] + H) for j in range(k + 1, min(len(hh), k + 1 + sg.max_bars)) if sg.exit[j]}
            fin_t = int(hh[min(len(hh) - 1, k + sg.max_bars), 0] + H)
            for cfg, dyn, rach in (("robot_actuel", False, False), ("sorties_dynamiques", True, False),
                                   ("dynamiques_rachat", True, True)):
                r = _chemin_robot(a, f, i0, (e1 - stop1) / e1, sorties_1h, fin_t, co, dyn, rach)
                if r is not None:
                    out[cfg].append({**base, **r})
    return out


def _chemin_robot(a: np.ndarray, f: dict[str, np.ndarray], i0: int, dist: float, sorties_1h: set[int], fin_t: int,
                  co: float, dyn: bool, rach: bool) -> dict[str, Any] | None:
    t, o, lo, c = a[:, 0], a[:, 1], a[:, 3], a[:, 4]
    n = len(c)
    mult, cycles, gains_q, i, t_entree = 1.0, 0, [], i0, int(t[i0])
    while True:
        e = o[i]
        suivi = SuiviDynamique(e, e * (1 - max(dist, 0.005)))
        vendre, px, j, dyn_vente = False, None, i, False
        for j in range(i, n):
            if vendre:
                px, dyn_vente = o[j], True
                break
            if lo[j] <= suivi.stop:
                px = min(o[j], suivi.stop)
                break
            if int(t[j]) + MIN in sorties_1h or int(t[j]) >= fin_t:
                px = o[j + 1] if j + 1 < n else c[j]
                break
            if dyn and suivi.evaluer(mesures_minute(f, j, c[j])).action == "vendre":
                vendre = True
        if px is None:
            return None if cycles == 0 else {"net": mult - 1, "t_entree": t_entree, "t_sortie": int(t[n - 1]),
                                             "cycles": cycles, "gains_quantite": gains_q}
        mult *= px * (1 - co) / (e * (1 + co))
        if not (rach and dyn_vente and cycles < 2):
            return {"net": mult - 1, "t_entree": t_entree, "t_sortie": int(t[j]), "cycles": cycles, "gains_quantite": gains_q}
        r = Rachat(px, int(t[j]) // 1000)
        achat = next((jj for jj in range(j + 1, min(n - 1, j + 240))
                      if r.evaluer(mesures_minute(f, jj, c[jj]), int(t[jj]) // 1000)[0]), None)
        if achat is None or int(t[achat]) >= fin_t:
            return {"net": mult - 1, "t_entree": t_entree, "t_sortie": int(t[j]), "cycles": cycles, "gains_quantite": gains_q}
        gains_q.append(px * (1 - co) / (o[achat + 1] * (1 + co)) - 1)
        cycles, i = cycles + 1, achat + 1


# ------------------------------------------------------------------ phase B : portefeuille (capital, risque, apprentissage)
def portefeuille(cands: list[dict[str, Any]], capital: float, debut_t: int, prix_jour: dict[str, dict[int, float]],
                 n_min_gate: int, seuil_gate: str) -> dict[str, Any]:
    """Traite les candidats dans l'ordre du temps ; l'apprentissage n'utilise que les résultats SORTIS avant l'entrée."""
    app = Apprentissage()
    sortis: list[tuple[int, str, float]] = []
    for x in cands:
        heapq.heappush(sortis, (x["t_sortie"] if "t_sortie" in x else x["t_sortie_1h"], x["cle"], x["net"] if "net" in x else x["net_1h"]))
    especes, ouvertes, trades = capital, [], []
    pris_par_marche: dict[str, int] = {}
    equite: dict[int, float] = {}
    jours = sorted({j for p in prix_jour.values() for j in p})
    ji = 0
    evts = sorted((x for x in cands if not x.get("apprentissage_seul") and x.get("t_entree", 0) >= debut_t),
                  key=lambda x: x["t_entree"])

    def fermer_jusqua(t_lim: int) -> None:
        nonlocal especes
        while ouvertes and ouvertes[0][0] <= t_lim:
            _, _, mt, x = heapq.heappop(ouvertes)
            especes += mt * (1 + x["net"])
            pris_par_marche.pop(x["marche"], None)

    def marquer(t_lim: int) -> None:
        nonlocal ji
        while ji < len(jours) and jours[ji] <= t_lim:
            j = jours[ji]
            fermer_jusqua(j)
            val = especes + sum(mt * prix_jour[x["marche"]].get(j, x["entree_px"]) / x["entree_px"] for _, _, mt, x in ouvertes)
            equite[j] = val
            ji += 1

    for x in evts:
        marquer(x["t_entree"])
        fermer_jusqua(x["t_entree"])
        while sortis and sortis[0][0] < x["t_entree"]:
            _, cle, net = heapq.heappop(sortis)
            app.ajouter(cle, net)
        r = app.resultats.get(x["cle"]) or []
        if seuil_gate == "robot":
            ok = len(r) >= n_min_gate and sum(r) / len(r) > 0
        else:
            ok = app.esperance(x["cle"])["autorise"]
        if not ok or x["marche"] in pris_par_marche or len(ouvertes) >= 5:
            continue
        eq = especes + sum(mt for _, _, mt, _ in ouvertes)
        mt = min(especes, eq * 0.25, eq * 0.01 / max(x["dist_stop"], 1e-6))
        if mt < MINIMUM_EUR:
            continue
        especes -= mt
        px0 = _prix_avant(prix_jour[x["marche"]], x["t_entree"])
        y = {**x, "montant": mt, "entree_px": px0}
        heapq.heappush(ouvertes, (x["t_sortie"], id(y), mt, y))
        pris_par_marche[x["marche"]] = 1
        trades.append(y)
    marquer(10**15)
    fermer_jusqua(10**15)
    return {"trades": trades, "equite": equite, "final": especes}


def _prix_avant(p: dict[int, float], t: int) -> float:
    ks = [k for k in p if k <= t]
    return p[max(ks)] if ks else next(iter(p.values()))


def mesures(res: dict[str, Any], capital: float, t0: int, t1: int, co_moy: float) -> dict[str, Any]:
    eq = {k: v for k, v in res["equite"].items() if t0 <= k <= t1}
    if len(eq) < 3:
        return {"jours": len(eq)}
    ks = sorted(eq)
    v = np.array([eq[k] for k in ks])
    rj = v[1:] / v[:-1] - 1
    tr = [x for x in res["trades"] if t0 <= x["t_entree"] <= t1]
    gains = [x["montant"] * x["net"] for x in tr]
    pos, neg = sum(g for g in gains if g > 0), -sum(g for g in gains if g < 0)
    random.seed(5)
    boot = sorted(float(np.mean(random.choices(list(rj), k=len(rj)))) for _ in range(2000))
    dd = float(np.min(v / np.maximum.accumulate(v) - 1))
    cyc = [g for x in tr for g in x.get("gains_quantite", [])]
    return {"jours": len(ks) - 1, "rentabilite_nette": float(v[-1] / v[0] - 1), "resultat_eur": float(v[-1] - v[0]),
            "rendement_quotidien_moyen": float(np.mean(rj)), "rendement_hebdomadaire_moyen": float((1 + np.mean(rj)) ** 7 - 1),
            "ic95_quotidien": [boot[50], boot[1949]], "transactions": len(tr),
            "taux_reussite": (sum(1 for g in gains if g > 0) / len(gains)) if gains else None,
            "facteur_profit": (pos / neg) if neg > 0 else (math.inf if pos > 0 else None), "perte_max": dd,
            "duree_moyenne_min": float(np.mean([(x["t_sortie"] - x["t_entree"]) / MIN for x in tr])) if tr else None,
            "frais_totaux_eur": float(sum(x["montant"] * 2 * co_moy for x in tr)),
            "cycles_vente_rachat": len(cyc), "gain_quantite_moyen_cycle": float(np.mean(cyc)) if cyc else None}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--marches", type=int, default=15)
    ap.add_argument("--jours", type=int, default=120)
    ap.add_argument("--chauffe", type=int, default=30)
    ap.add_argument("--out", default="reports/etude_adaptative.json")
    a = ap.parse_args()
    data = asyncio.run(telecharger(a.marches, a.jours))
    params = json.loads((Path(__file__).resolve().parents[1] / "config" / "strategies.json").read_text())
    cands: dict[str, list[dict[str, Any]]] = {k: [] for k in CONFIGS}
    cands["adaptative_maker"] = []
    prix_jour: dict[str, dict[int, float]] = {}
    cos = []
    tmin = max(int(d["m1"][0, 0]) for d in data.values())
    tmax = min(int(d["m1"][-1, 0]) for d in data.values())
    debut = tmin + a.chauffe * 86_400_000
    for m, d in data.items():
        arr = d["m1"]
        f = caracteristiques(arr[:, 1], arr[:, 2], arr[:, 3], arr[:, 4], arr[:, 5])
        vm = float(np.nanmedian(f["vol_min_eur"]))
        co, com = cout_ordre(d, vm), cout_ordre(d, vm, FRAIS_MAKER)
        cos.append(co)
        jour = (arr[:, 0] // 86_400_000).astype(int)
        prix_jour[m] = {int(j) * 86_400_000 + 86_400_000: float(arr[np.flatnonzero(jour == j)[-1], 4]) for j in np.unique(jour)}
        ad = candidats_adaptatifs(m, arr, f, co)
        cands["adaptative"] += ad
        for x in ad:   # variante maker : mêmes trajectoires, coûts recalculés (exécution maker NON garantie)
            cands["adaptative_maker"].append({**x, "net": (1 + x["net"]) * (1 + co) / (1 - co) * (1 - com) / (1 + com) - 1})
        rb = candidats_robot(m, d, arr, f, co, params)
        for k, v in rb.items():
            cands[k] += v
        i0 = int(np.searchsorted(arr[:, 0], debut))
        cands["achat_conservation"].append({"marche": m, "cle": "bh", "t_entree": int(arr[i0, 0]), "t_sortie": int(arr[-1, 0]),
                                            "net": arr[-1, 4] * (1 - co) / (arr[i0, 1] * (1 + co)) - 1, "dist_stop": 1.0})
        print(f"{m}: adaptative {len(ad)} signaux, robot {len(rb['robot_actuel'])}, coût par ordre {co:.4%}", flush=True)
    co_moy = float(np.mean(cos)) if cos else FRAIS_TAKER
    coupe = debut + int((tmax - debut) * 0.55)
    res: dict[str, Any] = {}
    for capital in (100.0, 500.0):
        for cfg, cs in cands.items():
            if cfg == "achat_conservation":
                n = len(cs)
                cs = [{**x, "dist_stop": 0.0025 * n} for x in cs]  # 1 % de risque / 0,25 % → 25 % chacun, plafonné
                r = _bh(cs, capital, prix_jour, debut)
            else:
                r = portefeuille(cs, capital, debut, prix_jour, 20, "robot" if cfg in ("robot_actuel", "sorties_dynamiques",
                                                                                        "dynamiques_rachat") else "adaptatif")
            res[f"{cfg}@{int(capital)}"] = {"etude": mesures(r, capital, debut, coupe, co_moy),
                                            "inedites": mesures(r, capital, coupe, tmax + 86_400_000, co_moy)}
    # apprentissage : statistiques par configuration et régime (toute la fenêtre, à titre descriptif)
    stats: dict[str, dict[str, Any]] = {}
    for x in cands["adaptative"]:
        s = stats.setdefault(x["cle"], {"n": 0, "somme": 0.0, "gagnants": 0})
        s["n"] += 1
        s["somme"] += x["net"]
        s["gagnants"] += x["net"] > 0
    stats = {k: {**v, "moyenne": v["somme"] / v["n"]} for k, v in sorted(stats.items())}
    # conditions de marché : jour haussier / baissier / latéral selon la moyenne des marchés retenus
    cond: dict[int, str] = {}
    for j in sorted({k for p in prix_jour.values() for k in p}):
        rs = [p[j] / p[j - 86_400_000] - 1 for p in prix_jour.values() if j in p and j - 86_400_000 in p]
        if rs:
            mr = float(np.mean(rs))
            cond[j] = "haussier" if mr > 0.015 else "baissier" if mr < -0.015 else "lateral"
    rapport = {"marches": {m: {"spread": d["spread"], "volume_24h": d["volume_24h"]} for m, d in data.items()},
               "debut_trading": debut, "coupe_inedites": coupe, "fin": tmax, "cout_moyen_par_ordre": co_moy,
               "resultats": res, "apprentissage_par_configuration": stats,
               "jours_par_condition": {k: sum(1 for v in cond.values() if v == k) for k in ("haussier", "baissier", "lateral")}}
    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    Path(a.out).write_text(json.dumps(rapport, indent=1, default=str))
    print("marches", list(data), "cout moyen par ordre", round(co_moy, 5), "conditions", rapport["jours_par_condition"])
    for k, v in res.items():
        for g in ("etude", "inedites"):
            x = v[g]
            if "rentabilite_nette" not in x:
                print(k, g, "données insuffisantes")
                continue
            print(f"{k:28} {g:8} net={x['rentabilite_nette']:+.4f} eur={x['resultat_eur']:+.2f} jour={x['rendement_quotidien_moyen']:+.5f} "
                  f"ic=[{x['ic95_quotidien'][0]:+.5f},{x['ic95_quotidien'][1]:+.5f}] semaine={x['rendement_hebdomadaire_moyen']:+.4f} "
                  f"n={x['transactions']} reussite={x['taux_reussite']} PF={x['facteur_profit']} dd={x['perte_max']:+.4f} "
                  f"duree={x['duree_moyenne_min']} frais={x['frais_totaux_eur']:.2f} cycles={x['cycles_vente_rachat']} "
                  f"gq={x['gain_quantite_moyen_cycle']}")
    for k, v in stats.items():
        print(f"APPRENTISSAGE {k:40} n={v['n']:5} moy={v['moyenne']:+.5f} gagnants={v['gagnants']}")
    return 0


def _bh(cs: list[dict[str, Any]], capital: float, prix_jour: dict[str, dict[int, float]], debut: int) -> dict[str, Any]:
    n = max(1, len(cs))
    part = capital / n
    if part < MINIMUM_EUR:
        cs, part = cs[: int(capital // MINIMUM_EUR)], MINIMUM_EUR
    equite: dict[int, float] = {}
    for j in sorted({k for p in prix_jour.values() for k in p}):
        if j < debut:
            continue
        v = capital - part * len(cs)
        for x in cs:
            p = prix_jour[x["marche"]]
            p0 = _prix_avant(p, x["t_entree"])
            v += part * (1 - FRAIS_TAKER) * p.get(j, p0) / p0
        equite[j] = v
    trades = [{**x, "montant": part} for x in cs]
    return {"trades": trades, "equite": equite, "final": list(equite.values())[-1] if equite else capital}


if __name__ == "__main__":
    raise SystemExit(main())

"""PATCH 23 (détection active des opportunités) — étude de LABORATOIRE des nouvelles stratégies et des nouvelles
méthodes de SORTIE sur bougies horaires RÉELLES Bitvavo. Aucune clé, aucun ordre, aucune activation.

Comparé, sur les mêmes marchés et la même période, avec le même simulateur que le moteur (`cycle.simuler` : latence
d'une bougie, frais preneur 0,25 % par ordre, demi-écart 0,05 %, glissement 0,10 %, stop ATR, durée maximale) :
- stratégies ACTIVES du moteur (`base.py`) et nouvelles stratégies (`opportunites.py` : retournement, creux_reprise) ;
- sorties : standard (règle du moteur), suiveur_active, securise_suiveur (PATCH 19), suiveur_volatilite,
  essoufflement, essoufflement_suiveur (nouvelles, laboratoire).

Validation chronologique : 60 % premiers de la période = CHOIX, 40 % suivants = JUGEMENT. Une combinaison n'est
« validée » que si, sur le CHOIX, elle passe la garde statistique du moteur (≥ 20 cycles, espérance > 0, t ≥ seuil
corrigé des comparaisons multiples) ET reste positive au JUGEMENT. Sinon elle RESTE au laboratoire (aucune activation
automatique dans tous les cas : l'activation exige l'autorisation du propriétaire).

Mesures : cycles, résultat net moyen et total après coûts, taux de réussite, perte maximale (cumul), ventes
prématurées (après une sortie hors stop, le prix monte encore d'au moins 3 % dans les 24 h), résultats par condition
de marché (régime connu à la clôture du signal).

  python scripts/etude_opportunites.py --markets BTC-EUR,ETH-EUR --out etude_opportunites.json
  python scripts/etude_opportunites.py --synthetique     (test du protocole, aucune conclusion)
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from dataclasses import replace
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend.core.config import load_strategy_params  # noqa: E402
from backend.models.regime import classify_regime  # noqa: E402
from backend.strategies.base import build_strategies  # noqa: E402
from backend.strategies.cycle import Regles, estimer, seuil_tests_multiples, simuler  # noqa: E402
from backend.strategies.opportunites import STRATEGIES_OPPORTUNITES  # noqa: E402

PART_CHOIX = 0.6
MIN_CYCLES = 20
SORTIES = ("standard", "suiveur_active", "securise_suiveur", "suiveur_volatilite", "essoufflement",
           "essoufflement_suiveur")
REGLES = Regles(frais=0.0025, demi_ecart=0.0005, glissement=0.001)
CONTINUATION, CONTINUATION_BARRES = 0.03, 24
MARCHES = ("BTC-EUR,ETH-EUR,SOL-EUR,XRP-EUR,ADA-EUR,DOGE-EUR,LINK-EUR,AVAX-EUR,DOT-EUR,LTC-EUR,BCH-EUR,TRX-EUR,"
           "ATOM-EUR,NEAR-EUR,UNI-EUR,ETC-EUR,XLM-EUR,FIL-EUR,AAVE-EUR,ALGO-EUR")


def charger(root: str, markets: list[str], minimum: int = 2000) -> dict[str, pd.DataFrame]:
    from backend.data.store import CandleStore
    st = CandleStore(root)
    out: dict[str, pd.DataFrame] = {}
    for m in markets:
        try:
            df = st.load_real(m, "1h")
        except Exception:  # noqa: BLE001,S112 — marché absent : visible dans la couverture
            continue
        if len(df) >= minimum:
            out[m] = df
    return out


def synthetique(n_marches: int = 3, n: int = 6000) -> dict[str, pd.DataFrame]:
    r = np.random.default_rng(7)
    out = {}
    for k in range(n_marches):
        c = 100 * np.exp(np.cumsum(r.normal(0, 0.01, n)))
        o = np.concatenate([[c[0]], c[:-1]])
        h = np.maximum(o, c) * (1 + np.abs(r.normal(0, 0.003, n)))
        lo = np.minimum(o, c) * (1 - np.abs(r.normal(0, 0.003, n)))
        idx = pd.Index(1_600_000_000_000 + np.arange(n, dtype="int64") * 3_600_000, dtype="int64")
        out[f"SYN{k}"] = pd.DataFrame({"open": o, "high": h, "low": lo, "close": c, "volume": r.exponential(10, n)},
                                      index=idx)
    return out


def perte_max(nets: list[float]) -> float:
    if not nets:
        return 0.0
    cum = np.cumsum(nets)
    pic = np.maximum.accumulate(np.concatenate([[0.0], cum]))[1:]
    return float((pic - cum).max())


def resume(cyc: list[dict[str, Any]]) -> dict[str, Any]:
    nets = [x["net"] for x in cyc]
    est = estimer(nets) if nets else {}
    hors_stop = [x for x in cyc if x["raison"] != "stop"]
    prem = sum(1 for x in hors_stop if x["continuation"])
    return {"cycles": len(nets), "moyenne": est.get("moyenne"), "t": est.get("t"),
            "total": float(np.sum(nets)) if nets else 0.0,
            "reussite": float(np.mean([n > 0 for n in nets])) if nets else None, "perte_max": perte_max(nets),
            "ventes_prematurees": prem, "taux_prematurees": prem / len(hors_stop) if hors_stop else None,
            "raisons": {r: sum(1 for x in cyc if x["raison"] == r) for r in sorted({x["raison"] for x in cyc})}}


def etudier(donnees: dict[str, pd.DataFrame]) -> dict[str, Any]:
    cfg = load_strategy_params()
    strategies: list[Any] = build_strategies(cfg) + [c() for c in STRATEGIES_OPPORTUNITES.values()]
    combinaisons = [(s.name, so) for s in strategies for so in SORTIES]
    seuil = seuil_tests_multiples(len(combinaisons))
    t_fin = max(int(df.index[-1]) for df in donnees.values())
    t_deb = min(int(df.index[0]) for df in donnees.values())
    coupe = int(t_deb + PART_CHOIX * (t_fin - t_deb))
    res: dict[str, Any] = {"seuil_t": seuil, "coupe_ms": coupe, "combinaisons": {}, "regimes": {}}
    par: dict[tuple[str, str], list[dict[str, Any]]] = {k: [] for k in combinaisons}
    t0 = time.process_time()
    for mk, df in donnees.items():
        reg = classify_regime(df)
        c = df["close"].to_numpy(float)
        h = df["high"].to_numpy(float)
        idx = df.index.to_numpy(dtype="int64")
        for s in strategies:
            sig = s.signals(df)
            for so in SORTIES:
                r = replace(REGLES, sortie=so, stop_mode="signal" if s.name in STRATEGIES_OPPORTUNITES else "atr")
                for x in simuler(df, sig, r):
                    j = x["sortie"]
                    fut = h[j:j + CONTINUATION_BARRES]
                    x["continuation"] = bool(len(fut) and fut.max() >= c[j - 1] * (1 + CONTINUATION))
                    x["regime"] = str(reg[x["signal"]])
                    x["periode"] = "choix" if idx[x["signal"]] < coupe else "jugement"
                    x["marche"] = mk
                    par[(s.name, so)].append(x)
    for (nom, so), cyc in par.items():
        ch = [x for x in cyc if x["periode"] == "choix"]
        ju = [x for x in cyc if x["periode"] == "jugement"]
        rc, rj = resume(ch), resume(ju)
        garde = bool(rc["cycles"] >= MIN_CYCLES and (rc["moyenne"] or 0) > 0 and (rc["t"] or 0) >= seuil)
        valide = garde and (rj["moyenne"] or 0) > 0
        par_regime = {}
        for g in sorted({x["regime"] for x in ju}):
            par_regime[g] = resume([x for x in ju if x["regime"] == g])
        res["combinaisons"][f"{nom}|{so}"] = {"strategie": nom, "sortie": so, "choix": rc, "jugement": rj,
                                               "garde_choix": garde, "valide": valide,
                                               "jugement_par_regime": par_regime}
    res["cpu_s"] = round(time.process_time() - t0, 1)
    # moteur actuel (stratégies actives, sortie standard) contre la meilleure sortie de laboratoire, au jugement
    actives = [s.name for s in build_strategies(cfg)]
    for so in SORTIES:
        ju = [x for nom in actives for x in par[(nom, so)] if x["periode"] == "jugement"]
        res.setdefault("actives_par_sortie", {})[so] = resume(ju)
    return res


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--markets", default=MARCHES)
    ap.add_argument("--root", default=os.environ.get("NELYQOR_MARKET_DATA", str(ROOT / "data" / "market")))
    ap.add_argument("--synthetique", action="store_true")
    ap.add_argument("--out", default="")
    a = ap.parse_args()
    if a.synthetique:
        donnees, source = synthetique(), "synthétique (test du protocole, AUCUNE conclusion)"
    else:
        donnees = charger(a.root, [m.strip() for m in a.markets.split(",") if m.strip()])
        source = "bougies horaires réelles Bitvavo"
    if not donnees:
        print("Aucune donnée : étude impossible (aucun résultat inventé).")
        return 2
    res = etudier(donnees)
    res["meta"] = {"source": source, "marches": {m: {"bougies": len(df), "debut_ms": int(df.index[0]),
                                                     "fin_ms": int(df.index[-1])} for m, df in donnees.items()}}
    if a.out:
        Path(a.out).write_text(json.dumps(res, ensure_ascii=False, indent=1, default=str))
    print(f"source : {source} ; marchés : {len(donnees)} ; seuil t : {res['seuil_t']:.2f} ; CPU {res['cpu_s']} s")
    print(f"{'combinaison':42s} {'n_ch':>5s} {'moy_ch':>8s} {'t_ch':>6s} {'n_ju':>5s} {'moy_ju':>8s} "
          f"{'reus_ju':>7s} {'pmax_ju':>7s} {'prem_ju':>7s} garde valide")
    for k, v in res["combinaisons"].items():
        c, j = v["choix"], v["jugement"]

        def f(x: float | None, p: str = "+.4f") -> str:
            return format(x, p) if x is not None else "—"
        print(f"{k:42s} {c['cycles']:5d} {f(c['moyenne']):>8s} {f(c['t'], '.2f'):>6s} {j['cycles']:5d} "
              f"{f(j['moyenne']):>8s} {f(j['reussite'], '.2f'):>7s} {f(j['perte_max'], '.3f'):>7s} "
              f"{f(j['taux_prematurees'], '.2f'):>7s} {str(v['garde_choix']):5s} {v['valide']}")
    print("stratégies actives (jugement) par méthode de sortie :")
    for so, v in res["actives_par_sortie"].items():
        print(f"  {so:22s} n={v['cycles']:5d} moyenne={v['moyenne'] if v['moyenne'] is None else round(v['moyenne'], 5)}"
              f" total={v['total']:+.3f} perte_max={v['perte_max']:.3f} prématurées={v['taux_prematurees']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

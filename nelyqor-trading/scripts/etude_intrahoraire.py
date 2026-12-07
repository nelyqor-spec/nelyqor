"""PATCH 23 — Étude de LABORATOIRE : détection intrahoraire (1, 5, 10, 15, 30 min) avec contexte 1 h / 4 h / 24 h.

Question : les stratégies ACTIVES du moteur (mêmes classes, mêmes paramètres, `config/strategies.json`) appliquées à des
bougies plus courtes — donc décidées sans attendre la clôture horaire — ont-elles une espérance nette positive après
frais, écart et glissement ? Et un filtre de tendance des unités longues (1 h, 4 h, 24 h) l'améliore-t-il ?

Garanties :
- CAUSAL : à l'instant t, seules les bougies COURTES clôturées (<= t) et les bougies LONGUES dont la clôture est
  <= la clôture de la bougie courte sont utilisées (`contexte_long`) ; aucune bougie incomplète n'est lue ;
- exécution réaliste : `cycle.simuler` (latence d'une bougie, frais preneur 0,25 % par ordre, demi-écart 0,10 %,
  glissement 0,10 %, stop ATR, durée maximale), comme le moteur ;
- validation chronologique : 60 % des journées pour choisir, 40 % suivants pour juger ; le choix n'utilise que la
  première partie (borne basse moyenne − 1 erreur type > 0, au moins 30 positions) ;
- RIEN n'est activé : le moteur décide toujours sur bougies 1 h. Les résultats négatifs sont publiés tels quels.

  python scripts/etude_intrahoraire.py --markets BTC-EUR,ETH-EUR --out etude_intrahoraire.json
  python scripts/etude_intrahoraire.py --synthetique   (test du protocole, aucune conclusion)
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend.core.config import load_strategy_params  # noqa: E402
from backend.strategies.base import Signals, build_strategies  # noqa: E402
from backend.strategies.cycle import Regles, estimer, simuler  # noqa: E402

M = 60_000
H = 3_600_000
UNITES = {"1m": M, "5m": 5 * M, "10m": 10 * M, "15m": 15 * M, "30m": 30 * M, "1h": H}
SOURCES = {"1m": "1m", "5m": "5m", "10m": "5m", "15m": "15m", "30m": "30m", "1h": "1h"}
LONGUES = {"1h": H, "4h": 4 * H, "24h": 24 * H}
REGLES = Regles(frais=0.0025, demi_ecart=0.001, glissement=0.001)
PART_CHOIX, MIN_POS = 0.6, 30
MARCHES = "BTC-EUR,ETH-EUR,SOL-EUR,XRP-EUR,ADA-EUR,DOGE-EUR,LINK-EUR,AVAX-EUR"


def agreger(df: pd.DataFrame, pas_src: int, pas: int) -> pd.DataFrame:
    """Bougies de `pas` construites UNIQUEMENT à partir de groupes COMPLETS de bougies sources (aucune bougie partielle)."""
    if pas == pas_src:
        return df
    n = pas // pas_src
    g = (df.index.to_numpy(dtype="int64") // pas) * pas
    agg = df.groupby(g).agg(open=("open", "first"), high=("high", "max"), low=("low", "min"), close=("close", "last"),
                              volume=("volume", "sum"), _n=("close", "size"))
    agg = agg[agg["_n"] == n].drop(columns="_n")
    agg.index = pd.Index(agg.index.astype("int64"), name=None)
    return agg


def contexte_long(court: pd.DataFrame, pas_court: int, base_1h: pd.DataFrame) -> dict[str, np.ndarray]:
    """Tendance (clôture > moyenne exponentielle 20) des unités longues, CONNUE à la clôture de chaque bougie courte :
    une bougie longue n'est utilisée que si sa clôture (ouverture + durée) est <= la clôture de la bougie courte."""
    fin_court = court.index.to_numpy(dtype="int64") + pas_court
    out: dict[str, np.ndarray] = {}
    for nom, pas in LONGUES.items():
        lg = agreger(base_1h, H, pas)
        if lg.empty:
            out[nom] = np.zeros(len(court), dtype=bool)
            continue
        haussier = (lg["close"] > lg["close"].ewm(span=20, adjust=False).mean()).to_numpy()
        fin_lg = lg.index.to_numpy(dtype="int64") + pas
        idx = np.searchsorted(fin_lg, fin_court, side="right") - 1      # dernière bougie longue CLÔTURÉE
        ok = idx >= 20
        val = np.zeros(len(court), dtype=bool)
        val[ok] = haussier[idx[ok]]
        out[nom] = val
    return out


def evaluer(df: pd.DataFrame, sig: Signals, coupe: int) -> dict[str, Any]:
    """Positions terminées réparties selon la bougie du SIGNAL : avant la coupe (choix) ou après (jugement)."""
    cyc = simuler(df, sig, REGLES)
    return {"choix": [c["net"] for c in cyc if c["signal"] < coupe],
            "jugement": [c["net"] for c in cyc if c["signal"] >= coupe]}


def resume(x: list[float], jours: float) -> dict[str, Any]:
    e = estimer(x, 1.0)
    return {"positions": e["n"], "esperance_nette": e["moyenne"], "t": e["t"], "borne_basse_1se": e["borne_basse"],
            "gagnantes": float(np.mean(np.asarray(x) > 0)) if x else None,
            "par_jour": round(e["n"] / jours, 2) if jours > 0 else None}


def etudier(donnees: dict[str, dict[str, pd.DataFrame]], strategies: list[Any]) -> dict[str, Any]:
    res: dict[str, Any] = {}
    for unite, pas in UNITES.items():
        for variante in ("seule", "tendance_1h_4h_24h"):
            for s in strategies:
                cle = f"{unite}|{s.name}|{variante}"
                choix: list[float] = []
                jugement: list[float] = []
                jours_c = jours_j = 0.0
                for _mk, d in donnees.items():
                    src = d.get(SOURCES[unite])
                    if src is None or src.empty or "1h" not in d:
                        continue
                    df = agreger(src, UNITES[SOURCES[unite]], pas)
                    if len(df) < 300:
                        continue
                    sig = s.signals(df)
                    if variante != "seule":
                        ctx = contexte_long(df, pas, d["1h"])
                        filtre = ctx["1h"] & ctx["4h"] & ctx["24h"]
                        sig = Signals(sig.entry & filtre, sig.exit, sig.strength, sig.max_bars)
                    coupe = int(len(df) * PART_CHOIX)
                    r = evaluer(df, sig, coupe)
                    choix += r["choix"]
                    jugement += r["jugement"]
                    duree_j = (int(df.index[-1]) - int(df.index[0])) / 86_400_000
                    jours_c += duree_j * PART_CHOIX
                    jours_j += duree_j * (1 - PART_CHOIX)
                rc, rj = resume(choix, jours_c), resume(jugement, jours_j)
                retenue = bool(rc["positions"] >= MIN_POS and (rc["borne_basse_1se"] or -1) > 0)
                res[cle] = {"unite": unite, "strategie": s.name, "variante": variante, "periode_choix": rc,
                            "periode_jugement": rj, "retenue_par_la_periode_de_choix": retenue}
    retenues = [v for v in res.values() if v["retenue_par_la_periode_de_choix"]]
    return {"configurations": res, "retenues": [f"{v['unite']}|{v['strategie']}|{v['variante']}" for v in retenues],
            "jugement_des_retenues": {f"{v['unite']}|{v['strategie']}|{v['variante']}": v["periode_jugement"]
                                      for v in retenues}}


def charger(root: str, marches: list[str]) -> dict[str, dict[str, pd.DataFrame]]:
    from backend.data.store import CandleStore
    st = CandleStore(root)
    out: dict[str, dict[str, pd.DataFrame]] = {}
    for m in marches:
        d = {}
        for iv in ("1m", "5m", "15m", "30m", "1h"):
            try:
                d[iv] = st.load_real(m, iv)
            except Exception:  # noqa: BLE001,S112 — unité absente : visible dans la couverture
                continue
        if "1h" in d:
            out[m] = d
    return out


def synthetique(marches: list[str], seed: int = 7) -> dict[str, dict[str, pd.DataFrame]]:
    rng = np.random.default_rng(seed)
    out = {}
    for m in marches:
        n = 60 * 24 * 40
        ts = 1_760_000_000_000 - 1_760_000_000_000 % H + np.arange(n, dtype="int64") * M
        c = 100 * np.exp(np.cumsum(rng.normal(0, 0.0012, n)))
        o = np.r_[c[0], c[:-1]]
        df = pd.DataFrame({"open": o, "high": np.maximum(o, c) * 1.0005, "low": np.minimum(o, c) * 0.9995, "close": c,
                           "volume": rng.uniform(1, 5, n)}, index=pd.Index(ts))
        out[m] = {"1m": df, "5m": agreger(df, M, 5 * M), "15m": agreger(df, M, 15 * M), "30m": agreger(df, M, 30 * M),
                  "1h": agreger(df, M, H)}
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--markets", default=MARCHES)
    ap.add_argument("--root", default=os.environ.get("NELYQOR_MARKET_DATA", str(ROOT / "data" / "market")))
    ap.add_argument("--synthetique", action="store_true")
    ap.add_argument("--out", default="etude_intrahoraire.json")
    a = ap.parse_args()
    t0 = time.time()
    mk = a.markets.split(",")
    donnees = synthetique(mk[:2]) if a.synthetique else charger(a.root, mk)
    strategies = build_strategies(load_strategy_params())
    r = etudier(donnees, strategies)
    r["source"] = ("SYNTHÉTIQUE (test du protocole, aucune conclusion)" if a.synthetique
                   else "RÉEL — API publique Bitvavo, bougies 1, 5, 15, 30 min et 1 h (10 min agrégées depuis 5 min)")
    r["couverture"] = {m: {iv: [str(pd.Timestamp(int(df.index[0]), unit="ms"))[:16],
                               str(pd.Timestamp(int(df.index[-1]), unit="ms"))[:16], len(df)] for iv, df in d.items()}
                       for m, d in donnees.items()}
    r["protocole"] = {"couts": REGLES.__dict__, "part_choix": PART_CHOIX, "min_positions": MIN_POS,
                      "critere": "moyenne − 1 erreur type > 0 sur la période de choix",
                      "contexte_long": "clôture > EMA20 sur 1 h, 4 h ET 24 h, bougies longues clôturées seulement",
                      "activation": "AUCUNE : laboratoire uniquement"}
    Path(a.out).write_text(json.dumps(r, indent=1, default=str))
    print(f"Source : {r['source']} ; {len(r['configurations'])} configurations ; {time.time() - t0:.0f} s")
    for k, v in sorted(r["configurations"].items()):
        c, j = v["periode_choix"], v["periode_jugement"]
        def f(x):
            return ("—" if x is None else f"{100 * x:+.3f} %")
        print(f"{k:42s} choix n={c['positions']:5d} {f(c['esperance_nette'])} t={c['t'] if c['t'] is None else round(c['t'], 2)}"
              f" | jugement n={j['positions']:5d} {f(j['esperance_nette'])} t={j['t'] if j['t'] is None else round(j['t'], 2)}"
              f"{'  RETENUE' if v['retenue_par_la_periode_de_choix'] else ''}")
    print("Retenues par la période de choix :", r["retenues"] or "aucune")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

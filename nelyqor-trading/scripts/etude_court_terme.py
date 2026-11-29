"""PATCH 5 — étude des stratégies candidates sur plusieurs unités de temps, AVANT toute intégration au moteur actif.

Données : bougies 5 min réelles (API publique Bitvavo), 15 et 30 min reconstruites par agrégation de bougies
complètes. Deux groupes de marchés : « étudiés » (rangs 1-12 par volume) et « inédits » (rangs 13-24). Trois fenêtres
consécutives de 30 jours (+ 10 jours d'amorçage des indicateurs, jamais tradés).

Simulation : portefeuille de 100 € fictifs, 3 positions au plus, réserve 10 %, minimum d'ordre 5 €, frais preneur
0,25 % à chaque exécution, glissement 10 points de base, latence d'une bougie, stops / objectifs / suivi propres à
chaque stratégie (backend/research/backtest.py, moteur figé). Comparaison : stratégies 1 h actuelles (avant) sur les
mêmes fenêtres et marchés.

Critère de VALIDATION fixé AVANT les résultats (une variante stratégie × unité de temps) :
  1. résultat net > 0 sur le groupe INÉDIT, sur au moins 2 des 3 fenêtres ;
  2. facteur de profit >= 1,15 et au moins 30 transactions sur l'ensemble des fenêtres du groupe INÉDIT ;
  3. borne basse (moyenne − 1 erreur type) du résultat net par transaction > 0 sur le groupe INÉDIT ;
  4. baisse maximale moyenne par fenêtre >= −15 %.
Seules les variantes validées peuvent être proposées pour la simulation active.

  python scripts/etude_court_terme.py --marches 12 --out reports/etude_court_terme.json
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import warnings  # noqa: E402

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

from backend.core.config import load_strategy_params  # noqa: E402
from backend.research.backtest import BTConfig, run_backtest  # noqa: E402
from backend.strategies.base import Signals, Strategy, build_strategies  # noqa: E402
from backend.strategies.court_terme import SelonRegime, bougies_superieures, candidates  # noqa: E402

DAY = 86_400_000
FENETRES = 3
JOURS = 30
AMORCE = 10


async def telecharger(rang: int, n: int, jours: int, root: Path) -> dict[str, pd.DataFrame]:
    from backend.data.downloader import download_market
    from backend.data.store import CandleStore
    from backend.market_data.bitvavo_rest import BitvavoREST

    rest = BitvavoREST()
    store = CandleStore(root)
    try:
        raw = {m["market"]: m for m in await rest.markets()}
        t24 = await rest.ticker_24h()
        vol = sorted(((float(x.get("volumeQuote") or 0), x["market"]) for x in t24
                      if str(x.get("market", "")).endswith("-EUR") and raw.get(x["market"], {}).get("status") == "trading"),
                     reverse=True)
        marches = [m for _, m in vol[rang:rang + n]]
        for m in marches:
            await download_market(rest, store, m, "5m", jours, pause_s=0.05)
    finally:
        await rest.client.aclose()
    return {m: store.load_real(m, "5m") for m in marches}


class Propre(Strategy):
    """Enveloppe de l'étude : force du signal sans valeur manquante (trous de cotation des marchés alignés), signaux
    inchangés. Évite une erreur du simulateur figé sur une force NaN."""

    def __init__(self, inner: Any) -> None:
        super().__init__({})
        self.inner, self.name = inner, inner.name

    def bt(self) -> dict[str, float]:
        return self.inner.bt() if hasattr(self.inner, "bt") else {}

    def signals(self, df: pd.DataFrame) -> Signals:
        s = self.inner.signals(df)
        return Signals(s.entry, s.exit, np.clip(np.nan_to_num(s.strength, nan=0.0), 0, 1), s.max_bars)


def aligner(data: dict[str, pd.DataFrame], minutes: int) -> dict[str, pd.DataFrame]:
    frames = {m: (d if minutes == 5 else bougies_superieures(d, minutes)) for m, d in data.items() if len(d)}
    idx = sorted(set().union(*(set(f.index) for f in frames.values())))
    out = {}
    for m, f in frames.items():
        g = f.reindex(idx)
        # trou INTERNE (aucune transaction pendant la bougie chez Bitvavo) = bougie plate au dernier prix, volume 0 ;
        # avant la cotation et après la dernière bougie : NaN (aucun prix inventé, aucune transaction possible)
        a, b = g["close"].first_valid_index(), g["close"].last_valid_index()
        inner = (g.index >= a) & (g.index <= b)
        c = g["close"].where(~inner, g["close"].ffill())
        for k in ("open", "high", "low"):
            g[k] = g[k].where(g[k].notna() | ~inner, c)
        g["close"], g["volume"] = c, g["volume"].where(g["volume"].notna() | ~inner, 0.0)
        out[m] = g
    return out


def mesurer(res: Any, jours: float) -> dict[str, Any]:
    tr = res.trades
    real = [t for t in tr if t.reason != "fin_de_test"]
    lat = [t for t in tr if t.reason == "fin_de_test"]
    pnl = [float(t.proceeds_eur - t.cost_eur) for t in real]
    eq = res.equity.dropna().to_numpy(float)
    peak = np.maximum.accumulate(eq) if len(eq) else eq
    dd = float(np.min(eq / peak - 1)) if len(eq) else 0.0
    gains = sum(x for x in pnl if x > 0)
    pertes = sum(x for x in pnl if x <= 0)
    return {"achats": len(tr), "ventes": len(real), "par_jour": round(len(tr) / jours, 2),
            "gagnantes": round(sum(1 for x in pnl if x > 0) / len(pnl), 3) if pnl else None,
            "gains_eur": round(gains, 3), "pertes_eur": round(pertes, 3), "realise_eur": round(gains + pertes, 3),
            "latent_eur": round(sum(float(t.proceeds_eur - t.cost_eur) for t in lat), 3),
            "rendement_net": round(float(eq[-1]) / 100 - 1, 4) if len(eq) else 0.0, "baisse_max": round(dd, 4),
            "frais_eur": round(float(res.fees_eur), 3), "pnl_par_trade": pnl + [float(t.proceeds_eur - t.cost_eur) for t in lat]}


def evaluer(data: dict[str, pd.DataFrame], strat: Any, minutes: int, fin_ms: int) -> list[dict[str, Any]]:
    al = aligner(data, minutes)
    out = []
    bt = strat.bt() if hasattr(strat, "bt") else {}
    cfg = BTConfig(initial_eur=100.0, fee_taker=0.0025, slippage_bps=10.0, latency_bars=1, min_order_eur=5.0,
                   max_positions=3, reserve_fraction=0.10,
                   **{k: v for k, v in bt.items() if k in ("atr_stop_mult", "take_profit_partial_r", "partial_fraction",
                                                            "atr_trail_mult", "min_hold_bars", "cooldown_bars")})
    for w in range(FENETRES):
        fin = fin_ms - (FENETRES - 1 - w) * JOURS * DAY
        debut = fin - JOURS * DAY
        sub = {m: d[(d.index >= debut - AMORCE * DAY) & (d.index < fin)] for m, d in al.items()}
        idx = next(iter(sub.values())).index
        start = int(np.searchsorted(idx.to_numpy(dtype="int64"), debut))
        res = run_backtest(sub, strat, cfg, trade_start=start)
        res.equity = res.equity.iloc[start:]
        out.append({"fenetre": w + 1, **mesurer(res, JOURS)})
    return out


def synthese(rows: list[dict[str, Any]]) -> dict[str, Any]:
    pnl = [x for r in rows for x in r["pnl_par_trade"]]
    gains = sum(r["gains_eur"] for r in rows)
    pertes = -sum(r["pertes_eur"] for r in rows)
    m = float(np.mean(pnl)) if pnl else 0.0
    se = float(np.std(pnl, ddof=1) / np.sqrt(len(pnl))) if len(pnl) > 1 else float("inf")
    return {"achats": sum(r["achats"] for r in rows), "ventes": sum(r["ventes"] for r in rows),
            "par_jour": round(sum(r["achats"] for r in rows) / (JOURS * len(rows)), 2),
            "gagnantes": round(float(np.mean([x > 0 for x in pnl])), 3) if pnl else None,
            "gains_eur": round(gains, 3), "pertes_eur": round(-pertes, 3),
            "realise_eur": round(sum(r["realise_eur"] for r in rows), 3),
            "latent_eur": round(sum(r["latent_eur"] for r in rows), 3),
            "rendement_net_moyen": round(float(np.mean([r["rendement_net"] for r in rows])), 4),
            "fenetres_positives": sum(1 for r in rows if r["rendement_net"] > 0),
            "baisse_max_moyenne": round(float(np.mean([r["baisse_max"] for r in rows])), 4),
            "facteur_profit": round(gains / pertes, 3) if pertes > 0 else None,
            "pnl_moyen_trade": round(m, 4), "borne_basse_trade": round(m - se, 4) if np.isfinite(se) else None}


def valide(inedit: dict[str, Any]) -> tuple[bool, list[str]]:
    c = {"positif_2_fenetres_sur_3": inedit["fenetres_positives"] >= 2,
         "facteur_profit_1_15": (inedit["facteur_profit"] or 0) >= 1.15,
         "30_transactions": inedit["achats"] >= 30,
         "borne_basse_positive": (inedit["borne_basse_trade"] or -1) > 0,
         "baisse_max_moyenne_sup_-15pc": inedit["baisse_max_moyenne"] >= -0.15}
    return all(c.values()), [k for k, v in c.items() if not v]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--marches", type=int, default=12)
    ap.add_argument("--out", default="reports/etude_court_terme.json")
    a = ap.parse_args()
    t0 = time.time()
    warnings.filterwarnings("ignore", category=RuntimeWarning)  # sorties lisibles (calculs NaN déjà neutralisés)
    jours = FENETRES * JOURS + AMORCE + 2
    with tempfile.TemporaryDirectory() as tmp:
        groupes = {"etudies": asyncio.run(telecharger(0, a.marches, jours, Path(tmp) / "a")),
                   "inedits": asyncio.run(telecharger(a.marches, a.marches, jours, Path(tmp) / "b"))}
    fin = min(int(d.index[-1]) for g in groupes.values() for d in g.values() if len(d)) // DAY * DAY
    variantes: list[tuple[str, Any, int]] = []
    for s in build_strategies(load_strategy_params()):
        variantes.append((f"avant:{s.name}@60", s, 60))
    for s in candidates():
        for mn in (5, 15, 30):
            variantes.append((f"{s.name}@{mn}", s, mn))
            variantes.append((f"{s.name}+regime@{mn}", SelonRegime(s), mn))
    resultats: dict[str, Any] = {}
    for nom, s, mn in variantes:
        r = {g: evaluer(d, Propre(s), mn, fin) for g, d in groupes.items()}
        syn = {g: synthese(v) for g, v in r.items()}
        ok, manque = valide(syn["inedits"])
        for v in r.values():
            for x in v:
                x.pop("pnl_par_trade", None)
        resultats[nom] = {"fenetres": r, "synthese": syn, "valide": ok and not nom.startswith("avant"),
                          "criteres_manques": manque}
        si = syn["inedits"]
        se = syn["etudies"]
        print(f"{nom:<34} ÉTUDIÉS achats={se['achats']:>4} {se['par_jour']:>5}/j gagn={se['gagnantes']} "
              f"réal={se['realise_eur']:>8} lat={se['latent_eur']:>7} rend={se['rendement_net_moyen']:>7} "
              f"DD={se['baisse_max_moyenne']:>7} | INÉDITS achats={si['achats']:>4} {si['par_jour']:>5}/j "
              f"gagn={si['gagnantes']} gains={si['gains_eur']:>7} pertes={si['pertes_eur']:>8} réal={si['realise_eur']:>8} "
              f"lat={si['latent_eur']:>7} rend={si['rendement_net_moyen']:>7} DD={si['baisse_max_moyenne']:>7} "
              f"PF={si['facteur_profit']} fen+={si['fenetres_positives']}/3 -> {'VALIDÉE' if resultats[nom]['valide'] else 'non validée'}")
    out = {"genere": time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime()), "fin_ms": fin,
           "marches": {g: sorted(d) for g, d in groupes.items()},
           "hypotheses": {"capital_eur": 100, "frais": 0.0025, "glissement_pb": 10, "max_positions": 3,
                          "fenetres": FENETRES, "jours_par_fenetre": JOURS},
           "critere": valide.__doc__ or "voir l'en-tête du script", "resultats": resultats,
           "validees": [k for k, v in resultats.items() if v["valide"]], "duree_s": round(time.time() - t0, 1)}
    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    Path(a.out).write_text(json.dumps(out, ensure_ascii=False, indent=1))
    print("VALIDÉES :", out["validees"] or "aucune")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

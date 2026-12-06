"""Évaluation des filtres candidats sur données INÉDITES (laboratoire isolé).

Protocole FIXÉ À L'AVANCE (avant de voir les résultats) :
- données : bougies 1 h réelles de Bitvavo (API publique), par marché ;
- découpage chronologique : les `warmup` premières bougies servent seulement à amorcer les indicateurs ; la période
  d'ÉVALUATION est la dernière moitié de l'historique restant (`test_frac` = 0,5). Les seuils des filtres sont fixés
  dans le code (backend/analyse/filtres.py) et ne sont JAMAIS ajustés sur ces données ;
- simulation (PATCH 15) : comptabilité de portefeuille `backend/research/portefeuille.py` sur les CYCLES COMPLETS de
  `cycle.simuler` — mêmes entrées, stops, invalidations, durées maximales et renouvellement que le moteur ; frais
  preneur, écart, glissement, latence d'une bougie, réserve et minimum d'ordre Bitvavo ;
- comparaison appariée sur les MÊMES marchés et la même période : variante filtrée contre stratégie d'origine ;
- critère de validation (tous requis) :
    1. borne basse de l'IC95 (bootstrap par blocs de 5 jours) de la différence de résultat JOURNALIER > 0 ;
    2. baisse maximale de la variante pas pire de plus de 5 points que celle de l'origine ;
    3. résultat net de la variante > 0 après frais ;
    4. au moins 30 transactions de la variante et au moins 90 jours d'évaluation.
Une variante validée n'est JAMAIS activée par le laboratoire : l'activation, en simulation seulement, est une décision
du propriétaire. Limite connue : les stratégies d'origine ont été conçues (phases 3-4) sur un historique qui recouvre
en partie cette période ; seul l'effet des FILTRES (nouveaux, seuils fixés a priori) y est hors échantillon. Les
périodes postérieures à la création des paramètres sont signalées à part (« prospectif »).
"""
from __future__ import annotations

import random
from collections import defaultdict
from typing import Any

import numpy as np
import pandas as pd

from ..analyse.filtres import FILTRES, AvecFiltre
from ..learning.bilan import max_drawdown
from ..research.backtest import BTConfig
from ..research.portefeuille import Parametres, simuler_portefeuille
from ..strategies.base import Strategy
from ..strategies.cycle import Regles

DAY = 86_400_000
CRITERE = {"ic95_basse_diff_journaliere": "> 0", "baisse_max_tolerance_points": 5, "resultat_net_variante": "> 0",
           "transactions_min": 30, "jours_min": 90, "bootstrap": "blocs de 5 jours, 2000 tirages, graine 7"}


def bootstrap_lower(xs: list[float], n_boot: int = 2000, seed: int = 7, block: int = 5, alpha: float = 0.05
                    ) -> float | None:
    """Borne basse de l'IC (1 − alpha) de la moyenne par bootstrap par blocs circulaires (dépendance temporelle)."""
    n = len(xs)
    if n < 2:
        return None
    rng = random.Random(seed)
    b = max(1, min(block, n))
    means = []
    for _ in range(n_boot):
        tot, k = 0.0, 0
        while k < n:
            s = rng.randrange(n)
            for j in range(b):
                if k >= n:
                    break
                tot += xs[(s + j) % n]
                k += 1
        means.append(tot / n)
    means.sort()
    return means[int(alpha * n_boot)]


def _run(df: pd.DataFrame, strat: Strategy, start: int, cfg: BTConfig) -> tuple[list[Any], pd.Series]:
    """PATCH 15 : même politique que le moteur (cycle complet) dans une comptabilité de portefeuille réelle."""
    regles = Regles(frais=cfg.fee_taker * cfg.fee_multiplier, glissement=cfg.slippage_bps / 1e4,
                    demi_ecart=0.0005 + cfg.spread_extra_bps / 2e4, latence=cfg.latency_bars, stop_atr=cfg.atr_stop_mult,
                    min_hold=cfg.min_hold_bars)
    res = simuler_portefeuille({"m": df}, {"m": strat.signals(df)}, regles,
                               Parametres(capital=cfg.initial_eur, reserve=cfg.reserve_fraction,
                                          min_ordre=cfg.min_order_eur, max_positions=cfg.max_positions),
                               debut=int(df.index[start]))
    eq = res["valeur"].reindex(df.index.astype("int64")).ffill().fillna(cfg.initial_eur) if res.get("disponible") \
        else pd.Series(cfg.initial_eur, index=df.index)
    return res.get("trades", []), eq


def _daily_pnl(trades: list[Any]) -> dict[int, float]:
    out: dict[int, float] = defaultdict(float)
    for t in trades:
        out[int(t.exit_ts) // DAY] += float(t.proceeds_eur - t.cost_eur)
    return out


def evaluate(data: dict[str, pd.DataFrame], strategies: list[Strategy], *, warmup: int = 250, test_frac: float = 0.5,
             rt_cost: float = 0.006, cfg: BTConfig | None = None, prospectif_depuis_ms: int | None = None
             ) -> dict[str, Any]:
    """Stratégies d'origine et variantes filtrées, sur la période d'évaluation de chaque marché (capital fictif de
    100 € par marché et par variante, comme le moteur figé). Renvoie résultats et verdicts."""
    cfg = cfg or BTConfig()
    per: dict[tuple[str, str], dict[str, Any]] = {}
    days_span: dict[str, tuple[int, int]] = {}
    for m, df in sorted(data.items()):
        df = df.dropna()
        if len(df) < warmup + 500:
            continue
        start = warmup + int((len(df) - warmup) * (1 - test_frac))
        days_span[m] = (int(df.index[start]), int(df.index[-1]))
        for s in strategies:
            variants: list[tuple[str, Strategy]] = [("origine", s)] + [(f, AvecFiltre(s, f, Regles(frais=max(0.0, rt_cost / 2 - 0.0015)))) for f in FILTRES]
            for vname, vs in variants:
                trades, eq = _run(df, vs, start, cfg)
                acc = per.setdefault((s.name, vname), {"trades": [], "dd": [], "marches": 0})
                acc["trades"] += trades
                acc["marches"] += 1
                seg = eq.iloc[start:].to_numpy(float)
                acc["dd"].append(max_drawdown(list(seg)) or 0.0)
    if not days_span:
        return {"disponible": False, "raison": f"aucun marché avec au moins {warmup + 500} bougies"}
    t0 = min(a for a, _ in days_span.values())
    t1 = max(b for _, b in days_span.values())
    n_days = (t1 - t0) / DAY
    resultats: list[dict[str, Any]] = []
    verdicts: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for (sname, vname), acc in sorted(per.items()):
        tr = acc["trades"]
        net = sum(float(t.proceeds_eur - t.cost_eur) for t in tr)
        wins = [float(t.proceeds_eur - t.cost_eur) for t in tr if t.proceeds_eur > t.cost_eur]
        losses = [float(t.cost_eur - t.proceeds_eur) for t in tr if t.proceeds_eur <= t.cost_eur]
        row: dict[str, Any] = {
            "strategie": sname, "variante": vname, "transactions": len(tr), "marches": acc["marches"],
            "resultat_net_eur": round(net, 4), "frais_eur": round(sum(float(t.fees_eur) for t in tr), 4),
            "taux_reussite": round(len(wins) / len(tr), 4) if tr else None,
            "facteur_profit": round(sum(wins) / sum(losses), 3) if losses and sum(losses) > 0 else None,
            "baisse_max_moyenne": round(float(np.mean(acc["dd"])), 4) if acc["dd"] else None,
        }
        if prospectif_depuis_ms:
            pt = [t for t in tr if int(t.entry_ts) >= prospectif_depuis_ms]
            row["prospectif"] = {"transactions": len(pt),
                                 "resultat_net_eur": round(sum(float(t.proceeds_eur - t.cost_eur) for t in pt), 4)}
        resultats.append(row)
        if vname == "origine":
            continue
        base = per[(sname, "origine")]
        d_var, d_base = _daily_pnl(tr), _daily_pnl(base["trades"])
        days = list(range(t0 // DAY, t1 // DAY + 1))
        diff = [d_var.get(d, 0.0) - d_base.get(d, 0.0) for d in days]
        low = bootstrap_lower(diff)
        dd_var = float(np.mean(acc["dd"])) if acc["dd"] else 0.0
        dd_base = float(np.mean(base["dd"])) if base["dd"] else 0.0
        checks = {
            "amelioration_significative": low is not None and low > 0,
            "baisse_max_acceptable": dd_var >= dd_base - 0.05,
            "rentable_apres_frais": net > 0,
            "assez_de_donnees": len(tr) >= 30 and n_days >= 90,
        }
        verdicts[vname].append({"strategie": sname, "ic95_basse_eur_jour": None if low is None else round(low, 5),
                                "resultat_net_eur": round(net, 4),
                                "resultat_origine_eur": round(sum(float(t.proceeds_eur - t.cost_eur)
                                                                  for t in base["trades"]), 4),
                                "controles": checks, "valide": all(checks.values())})
    synth = []
    for f in FILTRES:
        vlist = verdicts.get(f, [])
        ok = [v["strategie"] for v in vlist if v["valide"]]
        synth.append({"filtre": f, "valide": bool(vlist) and len(ok) == len(vlist), "strategies_validees": ok,
                      "strategies_testees": len(vlist),
                      "raison": ("validé pour toutes les stratégies testées" if vlist and len(ok) == len(vlist) else
                                 "aucune stratégie testée" if not vlist else
                                 f"validé pour {len(ok)} stratégie(s) sur {len(vlist)} : non activable globalement")})
    return {"disponible": True, "periode": {"debut_ms": t0, "fin_ms": t1, "jours": round(n_days, 1)},
            "marches": sorted(days_span), "resultats": resultats, "verdicts_detail": dict(verdicts),
            "verdicts_filtres": synth, "critere": CRITERE}


def evaluate_news(data: dict[str, pd.DataFrame], negatives: list[tuple[int, str]], strategies: list[Strategy],
                  rt_cost: float = 0.006, window_ms: int = DAY, horizon: int = 24) -> dict[str, Any]:
    """Filtre ACTUALITÉS : aucune entrée dans les 24 h suivant une actualité négative (piratage, faillite, radiation)
    citant la crypto. `negatives` = (heure de RÉCEPTION par le robot, symbole) : strictement point-in-time.
    On compare l'issue nette (après frais) des entrées que le filtre AURAIT retirées à celle des entrées conservées.
    Validation : au moins 30 entrées retirées ET borne haute de l'IC95 de leur issue moyenne < 0 ET issue moyenne des
    entrées retirées inférieure à celle des conservées."""
    blocked: list[float] = []
    kept: list[float] = []
    by_sym: dict[str, list[int]] = defaultdict(list)
    for ts, sym in negatives:
        by_sym[sym.upper()].append(int(ts))
    first = min((ts for ts, _ in negatives), default=None)
    for m, df in data.items():
        sym = m.split("-")[0].upper()
        df = df.dropna()
        if first is None or len(df) < 300:
            continue
        idx = df.index.to_numpy(dtype="int64")
        news = np.array(sorted(by_sym.get(sym, [])), dtype="int64")
        for s in strategies:
            sig = s.signals(df)
            ent = np.asarray(sig.entry, dtype=bool) & (idx >= first)  # seulement la période couverte par la collecte
            if not ent.any():
                continue
            o, c = df["open"].to_numpy(float), df["close"].to_numpy(float)
            for i in np.flatnonzero(ent):
                if i + 1 + horizon >= len(c):
                    continue
                r = float(c[i + 1 + horizon] / o[i + 1] - 1 - rt_cost)
                close_t = idx[i] + 3_600_000  # décision à la clôture de la bougie i
                k = np.searchsorted(news, close_t, side="right")
                recent = k > 0 and close_t - news[k - 1] <= window_ms
                (blocked if recent else kept).append(r)
    n_b = len(blocked)
    out: dict[str, Any] = {"actualites_negatives": len(negatives), "entrees_retirees": n_b, "entrees_conservees": len(kept),
                           "issue_moyenne_retirees": round(float(np.mean(blocked)), 6) if blocked else None,
                           "issue_moyenne_conservees": round(float(np.mean(kept)), 6) if kept else None,
                           "critere": "≥ 30 entrées retirées, borne haute IC95 de leur issue moyenne < 0, et issue "
                                      "moyenne des retirées < conservées (après frais)"}
    up = None
    if n_b >= 2:
        neg = [-x for x in blocked]
        lo = bootstrap_lower(neg, block=1)
        up = None if lo is None else -lo
    out["ic95_haute_retirees"] = None if up is None else round(up, 6)
    valide = (n_b >= 30 and up is not None and up < 0 and kept != [] and float(np.mean(blocked)) < float(np.mean(kept)))
    out["valide"] = bool(valide)
    out["raison"] = ("efficacité démontrée" if valide else
                     f"données insuffisantes ({n_b} entrée(s) concernée(s), 30 requises)" if n_b < 30 else
                     "efficacité non démontrée")
    out["usage"] = ("filtre de risque évalué ici seulement : le moteur ne lit pas les actualités ; aucune activation "
                    "automatique")
    return out

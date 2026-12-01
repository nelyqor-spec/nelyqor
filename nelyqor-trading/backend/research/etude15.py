"""PATCH 15c — laboratoire comparatif : anciennes stratégies (moteur actuel) contre stratégies par horizon.

Protocole (fixé AVANT de regarder les résultats, identique pour toutes les stratégies) :
1. Chaque marché est découpé CHRONOLOGIQUEMENT : construction (50 %), validation (25 %), période finale réservée (25 %),
   avec un embargo entre segments égal à la durée maximale de la stratégie (aucun chevauchement de positions).
2. Évaluation sur CYCLE COMPLET (`cycle.simuler`) avec les règles d'exécution du moteur : latence d'une bougie, frais
   taker, demi-écart, glissement, stop ATR, durée minimale, renouvellement de configuration.
3. Sélection sur la construction : n ≥ 20, espérance > 0 et t ≥ seuil corrigé de Bonferroni pour TOUTES les stratégies
   examinées (tests multiples). Confirmation sur la validation : n ≥ 20, espérance > 0, t ≥ 1,645.
4. Période finale examinée UNE fois : un avantage n'est déclaré « robuste » que si l'espérance y reste positive avec une
   probabilité bootstrap (blocs mensuels : dépendance entre marchés et dans le temps) d'espérance ≤ 0 inférieure à 10 %,
   ET reste positive en exécution dégradée.
5. Références : conserver les euros (0 %) et achat-conservation passif sur la même période (frais compris).
Aucune bougie n'est inventée : les NaN (avant cotation, trous) ne produisent aucun signal.
"""
from __future__ import annotations

from collections.abc import Callable
from typing import Any

import numpy as np
import pandas as pd

from ..data.resample import resample_ohlc
from ..strategies.base import Signals
from ..strategies.cycle import Regles, estimer, seuil_tests_multiples, simuler
from ..strategies.horizons import atr_de

SEGMENTS = (("construction", 0.0, 0.5), ("validation", 0.5, 0.75), ("finale", 0.75, 1.0))
MOIS_MS = 30 * 86_400_000


def regime(df: pd.DataFrame) -> np.ndarray:
    """Régime CAUSAL par bougie : haussier / baissier (prix vs moyenne 200 et pente), sinon « range »."""
    c = df["close"].to_numpy(float)
    m = pd.Series(c).rolling(200, min_periods=200).mean().to_numpy()
    pente = pd.Series(m).diff(20).to_numpy()
    out = np.full(len(c), "inconnu", dtype=object)
    with np.errstate(invalid="ignore"):
        out[(c > m) & (pente > 0)] = "haussier"
        out[(c < m) & (pente < 0)] = "baissier"
        out[(~np.isnan(m)) & (out == "inconnu")] = "range"
    return out


def preparer(df: pd.DataFrame, unite: str, source: str) -> pd.DataFrame:
    g = resample_ohlc(df, {"1d": "1D", "4h": "4h"}[unite]) if unite != source else df
    return g.dropna(subset=["open", "high", "low", "close"]) if len(g) else g


def evaluer(data: dict[str, pd.DataFrame], strategies: dict[str, Callable[[pd.DataFrame], Signals]], r: Regles,
            degrade: bool = False) -> dict[str, dict[str, list[dict[str, Any]]]]:
    """{stratégie: {segment: [positions]}} ; chaque position porte son marché, ses horodatages et son régime."""
    out: dict[str, dict[str, list[dict[str, Any]]]] = {s: {k: [] for k, _, _ in SEGMENTS} for s in strategies}
    regles = r.degradees() if degrade else r
    for mk, df in data.items():
        if len(df) < 300:
            continue
        ts = df.index.to_numpy(dtype="int64")
        a = atr_de(df)
        reg = regime(df)
        n = len(df)
        for nom, f in strategies.items():
            sig = f(df)
            emb = int(sig.max_bars) + regles.latence + 1
            for seg, d0, d1 in SEGMENTS:
                debut = int(n * d0) + (emb if d0 > 0 else 0)
                fin = int(n * d1) - (emb if d1 < 1 else 0)
                for p in simuler(df, sig, regles, debut, fin, a):
                    if d1 < 1 and p["sortie"] >= int(n * d1):
                        continue                    # la position déborderait sur le segment suivant : exclue
                    out[nom][seg].append({**p, "marche": mk, "ts_entree": int(ts[p["entree"]]),
                                          "ts_sortie": int(ts[p["sortie"]]), "regime": reg[p["signal"]]})
    return out


def bootstrap_mensuel(pos: list[dict[str, Any]], tirages: int = 2000, graine: int = 7) -> dict[str, Any]:
    """Incertitude de l'espérance par bootstrap en BLOCS d'un mois calendaire (positions simultanées sur plusieurs
    marchés et autocorrélation : les rééchantillonner une par une sous-estimerait l'incertitude)."""
    if len(pos) < 2:
        return {"ic90": None, "p_negative": None, "blocs": 0}
    blocs: dict[int, list[float]] = {}
    for p in pos:
        blocs.setdefault(p["ts_entree"] // MOIS_MS, []).append(p["net"])
    groupes = [np.asarray(v) for v in blocs.values()]
    rng = np.random.default_rng(graine)
    moy = np.empty(tirages)
    for t in range(tirages):
        tir = [groupes[i] for i in rng.integers(0, len(groupes), len(groupes))]
        x = np.concatenate(tir)
        moy[t] = x.mean()
    return {"ic90": [float(np.quantile(moy, 0.05)), float(np.quantile(moy, 0.95))],
            "p_negative": float((moy <= 0).mean()), "blocs": len(groupes)}


def metriques(pos: list[dict[str, Any]], r: Regles, barres_totales: int, n_marches: int) -> dict[str, Any]:
    if not pos:
        return {"n": 0, "note": "aucune position terminée"}
    x = np.array([p["net"] for p in pos])
    gains, pertes = x[x > 0], x[x <= 0]
    e = estimer(x)
    # courbe : chaque marché reçoit 1/n_marches du capital ; une position à la fois par stratégie et par marché
    ordre = sorted(pos, key=lambda p: p["ts_sortie"])
    courbe = np.cumsum([p["net"] / max(1, n_marches) for p in ordre])
    pic = np.maximum.accumulate(np.concatenate([[0.0], courbe]))
    dd = float((np.concatenate([[0.0], courbe]) - pic).min())
    cout = 2 * (r.frais + r.demi_ecart + r.glissement)
    return {
        "n": int(len(x)), "resultat_net_cumule": float(courbe[-1]), "esperance": e["moyenne"], "t": e["t"],
        "taux_reussite": float((x > 0).mean()), "gain_moyen": float(gains.mean()) if len(gains) else None,
        "perte_moyenne": float(pertes.mean()) if len(pertes) else None,
        "profit_factor": (float(gains.sum() / -pertes.sum()) if len(pertes) and pertes.sum() < 0 else None),
        "profit_factor_note": None if len(pertes) and pertes.sum() < 0 else "aucune perte : non défini",
        "drawdown_max": dd, "couts_par_position": cout, "couts_totaux": float(cout * len(x) / max(1, n_marches)),
        "exposition": float(sum(p["barres"] for p in pos) / max(1, barres_totales)),
        "duree_mediane_barres": float(np.median([p["barres"] for p in pos])),
        "sorties": {k: int(sum(1 for p in pos if p["raison"] == k)) for k in ("stop", "invalidation", "durée maximale")},
        "par_regime": {g: {"n": int(len(v)), "esperance": float(np.mean(v))}
                       for g in ("haussier", "baissier", "range")
                       if (v := [p["net"] for p in pos if p["regime"] == g])},
        "incertitude": bootstrap_mensuel(pos),
    }


def references(data: dict[str, pd.DataFrame], r: Regles) -> dict[str, dict[str, Any]]:
    """Achat-conservation passif par segment (moyenne des marchés, frais d'un aller-retour) et euros conservés."""
    out: dict[str, dict[str, Any]] = {}
    for seg, d0, d1 in SEGMENTS:
        rend = []
        for df in data.values():
            c = df["close"].to_numpy(float)
            o = df["open"].to_numpy(float)
            n = len(c)
            i, j = int(n * d0), max(int(n * d0), int(n * d1) - 1)
            if j - i < 2 or not (o[i] > 0 and c[j] > 0):
                continue
            cout = r.frais + r.demi_ecart + r.glissement
            rend.append(c[j] * (1 - cout) / (o[i] * (1 + cout)) - 1)
        out[seg] = {"achat_conservation_moyen": float(np.mean(rend)) if rend else None,
                    "marches": len(rend), "euros_conserves": 0.0}
    return out


def selection(res: dict[str, dict[str, list[dict[str, Any]]]], m: int) -> dict[str, Any]:
    """Protocole de sélection (fixé à l'avance) ; m = nombre TOTAL de stratégies examinées dans l'étude."""
    seuil = seuil_tests_multiples(m)
    out: dict[str, Any] = {"seuil_construction": seuil, "seuil_validation": 1.645, "strategies": {}}
    for nom, segs in res.items():
        c = estimer([p["net"] for p in segs["construction"]])
        v = estimer([p["net"] for p in segs["validation"]])
        ok_c = c["n"] >= 20 and (c["moyenne"] or 0) > 0 and (c["t"] or 0) >= seuil
        ok_v = ok_c and v["n"] >= 20 and (v["moyenne"] or 0) > 0 and (v["t"] or 0) >= 1.645
        raison = ("retenue sur construction et confirmée en validation" if ok_v else
                  "retenue sur construction mais NON confirmée en validation" if ok_c else
                  f"rejetée sur construction (n = {c['n']}, espérance = "
                  f"{'—' if c['moyenne'] is None else f'{c['moyenne']:+.4%}'}, t = "
                  f"{'—' if c['t'] is None else f'{c['t']:.2f}'} < {seuil:.2f} requis)")
        out["strategies"][nom] = {"construction": ok_c, "validation": ok_v, "raison": raison}
    return out


def verdict(finale: dict[str, Any], degradee: dict[str, Any], validee: bool) -> str:
    if not validee:
        return "non retenue (sélection/validation)"
    inc = (finale.get("incertitude") or {}).get("p_negative")
    if finale.get("n", 0) < 20:
        return "validée mais trop peu de positions sur la période finale : avantage NON établi"
    if (finale.get("esperance") or 0) <= 0:
        return "validée mais espérance négative sur la période finale : avantage NON établi"
    if inc is None or inc >= 0.10:
        return f"espérance positive sur la période finale mais incertaine (P(≤0) = {inc}) : avantage NON établi"
    if (degradee.get("esperance") or 0) <= 0:
        return "positive en conditions normales mais NÉGATIVE en exécution dégradée : avantage fragile, NON établi"
    return "avantage ROBUSTE sur la période finale (sous réserve : un seul échantillon historique)"

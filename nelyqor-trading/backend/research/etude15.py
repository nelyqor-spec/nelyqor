"""PATCH 15c — laboratoire comparatif : anciennes stratégies (moteur actuel) contre stratégies par horizon.

Protocole (fixé AVANT de regarder les résultats, identique pour toutes les stratégies) :
1. La plage commune des marchés est découpée aux mêmes dates UTC : construction (50 %), validation (25 %), période finale réservée (25 %),
   avec un embargo entre segments égal à la durée maximale de la stratégie (aucun chevauchement de positions).
2. Évaluation sur CYCLE COMPLET (`cycle.simuler`) avec les règles d'exécution du moteur : latence d'une bougie, frais
   taker, demi-écart, glissement, stop ATR, durée minimale, renouvellement de configuration.
   En présence de trous, les délais de remplissage et d’échéance restent en temps écoulé ; une ouverture non
   observée n’est pas assimilée à la suivante. Les cycles ayant traversé un trou sont dénombrés séparément.
3. Sélection sur la construction : n ≥ 20, espérance > 0 et t ≥ seuil corrigé de Bonferroni pour TOUTES les stratégies
   examinées (tests multiples). Confirmation sur la validation : n ≥ 20, espérance > 0, t ≥ 1,645.
4. Période finale examinée UNE fois : un avantage n'est déclaré « robuste » que si l'espérance y reste positive avec une
   part des tirages bootstrap d'espérance ≤ 0 inférieure à 10 %, avec au moins six blocs mensuels actifs,
   ET reste positive en exécution dégradée.
5. Références : conserver les euros (0 %) et achat-conservation passif sur la même période (frais compris).
Aucune bougie n'est inventée : les NaN (avant cotation, trous) ne produisent aucun signal.
"""
from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable
from datetime import datetime, timezone
from math import fsum
from typing import Any

import numpy as np
import pandas as pd

from ..data.resample_strict import resample_ohlc_strict
from ..strategies.base import Signals
from ..strategies.cycle import Regles, estimer, seuil_tests_multiples, simuler
from ..strategies.horizons import atr_de

SEGMENTS = (("construction", 0.0, 0.5), ("validation", 0.5, 0.75), ("finale", 0.75, 1.0))
MIN_BLOCS_VERDICT = 6  # garde-fou de recherche, pas une garantie d'indépendance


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
    g = resample_ohlc_strict(df, {"1d": "1D", "4h": "4h"}[unite],
                      pas_source_ms=pd.Timedelta(source) // pd.Timedelta(milliseconds=1)) if unite != source else df
    return g.dropna(subset=["open", "high", "low", "close"]) if len(g) else g


def bornes_communes(data: dict[str, pd.DataFrame], pas_ms: int) -> dict[str, tuple[int, int]]:
    """Intersection des plages observées ; l'amorçage avant la plage commune est conservé."""
    if pas_ms <= 0:
        raise ValueError("pas de bougie invalide")
    series = [df.index for df in data.values() if len(df) >= 300]
    if not series:
        return {}
    if any(not idx.is_monotonic_increasing or not idx.is_unique for idx in series):
        raise ValueError("horodatages non strictement croissants")
    debut = max(int(idx[0]) for idx in series)
    dernier = min(int(idx[-1]) for idx in series)
    if dernier < debut:
        return {}
    n = (dernier - debut) // pas_ms + 1
    if n < 4:
        return {}
    return {seg: (debut + int(n * f0) * pas_ms, debut + int(n * f1) * pas_ms)
            for seg, f0, f1 in SEGMENTS}


def evaluer(data: dict[str, pd.DataFrame], strategies: dict[str, Callable[[pd.DataFrame], Signals]], r: Regles,
            degrade: bool = False, *, pas_ms: int = 3_600_000,
            diagnostics: dict[str, dict[str, dict[str, int]]] | None = None,
            ) -> dict[str, dict[str, list[dict[str, Any]]]]:
    """Cycles et échéances sur l'horloge réelle, avec clôtures dans le même segment.

    `diagnostics` restitue des décomptes par stratégie et segment, pas une preuve d'exécution ou d'annulation.
    """
    out: dict[str, dict[str, list[dict[str, Any]]]] = {s: {k: [] for k, _, _ in SEGMENTS} for s in strategies}
    if diagnostics is not None:
        diagnostics.update({s: {k: {"entrees_indeterminees": 0, "cycles_avec_trou": 0}
                                for k, _, _ in SEGMENTS}
                            for s in strategies})
    regles = r.degradees() if degrade else r
    bornes = bornes_communes(data, pas_ms)
    if not bornes:
        return out
    for mk, df in data.items():
        if len(df) < 300:
            continue
        ts = df.index.to_numpy(dtype="int64")
        a = atr_de(df)
        reg = regime(df)
        for nom, f in strategies.items():
            sig = f(df)
            emb = (int(sig.max_bars) + regles.latence + 1) * pas_ms
            for seg, f0, f1 in SEGMENTS:
                lo, hi = bornes[seg]
                debut = int(np.searchsorted(ts, lo + (emb if f0 > 0 else 0)))
                fin = int(np.searchsorted(ts, hi - (emb if f1 < 1 else 0)))
                if debut >= fin:
                    continue
                borne = int(np.searchsorted(ts, hi))
                compteurs: dict[str, int] = {}
                cycles = simuler(df.iloc[:borne], sig, regles, debut, fin, a[:borne],
                                 compteurs=compteurs if diagnostics is not None else None, pas_ms=pas_ms)
                if diagnostics is not None:
                    d = diagnostics[nom][seg]
                    d["entrees_indeterminees"] += compteurs.get("entrees_indeterminees", 0)
                    d["cycles_avec_trou"] += sum(bool(p["trou_donnees"]) for p in cycles)
                for p in cycles:
                    out[nom][seg].append({**p, "marche": mk, "ts_entree": int(ts[p["entree"]]),
                                          "ts_sortie": int(ts[p["sortie"]]), "regime": reg[p["signal"]]})
    return out


def bootstrap_mensuel(pos: list[dict[str, Any]], tirages: int = 2000, graine: int = 7) -> dict[str, Any]:
    """Incertitude de l'espérance par bootstrap en BLOCS d'un mois calendaire (positions simultanées sur plusieurs
    marchés et autocorrélation : les rééchantillonner une par une sous-estimerait l'incertitude)."""
    blocs: dict[tuple[int, int], list[float]] = {}
    for p in pos:
        date = datetime.fromtimestamp(p["ts_entree"] / 1000, tz=timezone.utc)
        blocs.setdefault((date.year, date.month), []).append(p["net"])
    if len(blocs) < 2:
        # Un bloc recopié à chaque tirage ne mesure aucune dispersion.
        return {"ic90": None, "p_negative": None, "blocs": len(blocs)}
    groupes = [np.asarray(blocs[k]) for k in sorted(blocs)]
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
    # Courbe additive des résultats réalisés, pas une valorisation de portefeuille.
    # ts_sortie est l'ouverture de la bougie de sortie, pas l'instant précis d'un stop.
    # Un point par bougie évite d'inventer une succession entre ses clôtures.
    par_bougie: dict[int, list[float]] = defaultdict(list)
    for p in pos:
        par_bougie[p["ts_sortie"]].append(float(p["net"]))
    poids = max(1, n_marches)
    courbe = np.cumsum([0.0] + [fsum(par_bougie[t]) / poids for t in sorted(par_bougie)])
    pic = np.maximum.accumulate(courbe)
    dd = float((courbe - pic).min())
    cout = 2 * (r.frais + r.demi_ecart + r.glissement)
    return {
        "n": int(len(x)), "resultat_net_cumule": float(courbe[-1]), "esperance": e["moyenne"], "t": e["t"],
        "taux_reussite": float((x > 0).mean()), "gain_moyen": float(gains.mean()) if len(gains) else None,
        "perte_moyenne": float(pertes.mean()) if len(pertes) else None,
        "profit_factor": (float(gains.sum() / -pertes.sum()) if len(pertes) and pertes.sum() < 0 else None),
        "profit_factor_note": None if len(pertes) and pertes.sum() < 0 else "aucune perte : non défini",
        "drawdown_max": dd, "drawdown_base": "resultats_realises_par_bougie",
        "bougies_sorties_multiples": sum(len(g) > 1 for g in par_bougie.values()),
        "couts_par_position": cout, "couts_totaux": float(cout * len(x) / max(1, n_marches)),
        "exposition": float(sum(p["barres"] for p in pos) / max(1, barres_totales)),
        "duree_mediane_barres": float(np.median([p["barres"] for p in pos])),
        "sorties": {k: int(sum(1 for p in pos if p["raison"] == k)) for k in ("stop", "invalidation", "durée maximale")},
        "par_regime": {g: {"n": int(len(v)), "esperance": float(np.mean(v))}
                       for g in ("haussier", "baissier", "range")
                       if (v := [p["net"] for p in pos if p["regime"] == g])},
        "incertitude": bootstrap_mensuel(pos),
    }


def references(data: dict[str, pd.DataFrame], r: Regles, *, pas_ms: int = 3_600_000
               ) -> dict[str, dict[str, Any]]:
    """Achat-conservation passif et euros aux mêmes bornes, sans décaler un point manquant."""
    out: dict[str, dict[str, Any]] = {}
    bornes = bornes_communes(data, pas_ms)
    for seg, (lo, hi) in bornes.items():
        rend = []
        for df in data.values():
            if len(df) < 300 or hi - lo < 3 * pas_ms or lo not in df.index or hi - pas_ms not in df.index:
                continue
            o, c = float(df.at[lo, "open"]), float(df.at[hi - pas_ms, "close"])
            if not (o > 0 and c > 0):
                continue
            cout = r.frais + r.demi_ecart + r.glissement
            rend.append(c * (1 - cout) / (o * (1 + cout)) - 1)
        out[seg] = {"achat_conservation_moyen": float(np.mean(rend)) if len(rend) else None,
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
    stats = finale.get("incertitude") or {}
    inc = stats.get("p_negative")
    if finale.get("n", 0) < 20:
        return "validée mais trop peu de positions sur la période finale : avantage NON établi"
    if (finale.get("esperance") or 0) <= 0:
        return "validée mais espérance négative sur la période finale : avantage NON établi"
    if (stats.get("blocs") or 0) < MIN_BLOCS_VERDICT:
        return f"trop peu de blocs mensuels actifs (minimum {MIN_BLOCS_VERDICT}) : avantage NON établi"
    if inc is None or inc >= 0.10:
        return f"espérance positive sur la période finale mais incertaine (part des tirages ≤ 0 = {inc}) : avantage NON établi"
    if (degradee.get("esperance") or 0) <= 0:
        return "positive en conditions normales mais NÉGATIVE en exécution dégradée : avantage fragile, NON établi"
    return "avantage ROBUSTE sur la période finale (sous réserve : un seul échantillon historique)"

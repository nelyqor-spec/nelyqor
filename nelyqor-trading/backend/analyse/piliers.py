"""Trois piliers d'analyse, calculés sur les bougies 1 h CLÔTURÉES d'une crypto (aucune donnée future).

1. Graphique et technique : tendance (moyennes 50/200), élan (MACD, RSI), force de tendance (ADX), position dans les
   bandes de Bollinger, cassure du canal 48 h, régime de marché.
2. Mathématique et statistique : volatilité réalisée et son rang dans l'historique propre de la crypto, écart à la
   moyenne (z-score), autocorrélation des rendements (avec seuil de significativité), asymétrie et queues épaisses,
   perte moyenne extrême (CVaR 95 %), baisse depuis le plus haut.
3. Historique propre à la crypto : comment chaque stratégie s'est comportée PAR LE PASSÉ sur CETTE crypto (signaux
   indépendants, après frais), et les transactions déjà réalisées par la simulation sur cette crypto.

Chaque pilier renvoie une LECTURE (favorable / neutre / défavorable / indéterminée) et des CONSTATS chiffrés. Ce sont
des indications NON calibrées : ni probabilité, ni prévision de prix. Les piliers n'interviennent pas dans les
décisions actives ; seuls des filtres dérivés et VALIDÉS par le laboratoire peuvent l'être, sur décision du
propriétaire (backend/analyse/filtres.py).
"""
from __future__ import annotations

import math
from typing import Any

import numpy as np
import pandas as pd

from ..features import indicators as ind
from ..models.regime import classify_regime
from ..portfolio.decision import nets_cycle
from ..strategies.cycle import Regles
from ..portfolio.risk import cvar

FAV, NEU, DEF, IND = "favorable", "neutre", "défavorable", "indéterminée"
MIN_BARS = 250


def _f(x: Any, nd: int = 4) -> float | None:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return round(v, nd) if math.isfinite(v) else None


def technique(df: pd.DataFrame) -> dict[str, Any]:
    c = df["close"].to_numpy(float)
    h, lo = df["high"].to_numpy(float), df["low"].to_numpy(float)
    e50, e200 = ind.ema(c, 50), ind.ema(c, 200)
    _, _, hist = ind.macd(c)
    rsi = ind.rsi(c)
    adx = ind.adx(h, lo, c)
    mid, up, dn = ind.bollinger(c)
    ch_hi, ch_lo = ind.channel_high(h, 48), ind.channel_low(lo, 48)
    reg = str(classify_regime(df)[-1])
    obs: list[str] = []
    score = 0.0
    if c[-1] > e50[-1] > e200[-1]:
        score += 1
        obs.append("tendance haussière : prix au-dessus des moyennes 50 h et 200 h, alignées")
    elif c[-1] < e50[-1] < e200[-1]:
        score -= 1
        obs.append("tendance baissière : prix sous les moyennes 50 h et 200 h, alignées")
    else:
        obs.append("pas de tendance alignée (moyennes 50 h / 200 h croisées)")
    if np.isfinite(hist[-1]):
        score += 0.5 if hist[-1] > 0 else -0.5
        obs.append(f"élan MACD {'positif' if hist[-1] > 0 else 'négatif'}")
    r = float(rsi[-1]) if np.isfinite(rsi[-1]) else None
    if r is not None:
        obs.append(f"RSI 14 : {r:.0f}" + (" (suracheté)" if r > 70 else " (survendu)" if r < 30 else ""))
    a = float(adx[-1]) if np.isfinite(adx[-1]) else None
    if a is not None:
        obs.append(f"ADX 14 : {a:.0f} ({'tendance marquée' if a > 25 else 'tendance faible'})")
    pb = None
    if np.isfinite(up[-1]) and np.isfinite(dn[-1]) and up[-1] > dn[-1]:
        pb = float((c[-1] - dn[-1]) / (up[-1] - dn[-1]))
        obs.append(f"position dans les bandes de Bollinger : {pb * 100:.0f} %")
    if len(c) > 49 and np.isfinite(ch_hi[-2]) and c[-1] > ch_hi[-2]:
        obs.append("cassure du plus haut des 48 dernières heures")
    elif len(c) > 49 and np.isfinite(ch_lo[-2]) and c[-1] < ch_lo[-2]:
        obs.append("cassure du plus bas des 48 dernières heures")
    obs.append(f"régime de marché : {reg}")
    # PATCH 3 — plusieurs horizons : pente des moyennes ≈ 1 h (EMA 50), ≈ 4 h (EMA 200) et ≈ journalière (EMA 600)
    horizons: dict[str, str] = {}
    for lib, span, lag in (("court (heures)", 50, 6), ("moyen (≈ 4 h)", 200, 24), ("long (jours)", 600, 72)):
        if len(c) >= span + lag:
            e = ind.ema(c, span)
            pente = (e[-1] / e[-1 - lag] - 1) if e[-1 - lag] else 0.0
            horizons[lib] = "hausse" if pente > 0.005 else "baisse" if pente < -0.005 else "stagnation"
    if horizons:
        obs.append("horizons : " + ", ".join(f"{k} {v}" for k, v in horizons.items()))
    lecture = FAV if score >= 1 else DEF if score <= -1 else NEU
    return {"lecture": lecture, "score": round(score / 1.5, 3), "constats": obs,
            "valeurs": {"rsi14": _f(r, 1), "adx14": _f(a, 1), "macd_hist": _f(hist[-1], 8), "bollinger_pb": _f(pb, 3),
                        "ema50": _f(e50[-1], 8), "ema200": _f(e200[-1], 8), "regime": reg, "horizons": horizons}}


def statistique(df: pd.DataFrame) -> dict[str, Any]:
    c = df["close"].to_numpy(float)
    lr = np.diff(np.log(c))
    lr = lr[np.isfinite(lr)]
    obs: list[str] = []
    if len(lr) < 100:
        return {"lecture": IND, "constats": ["historique insuffisant pour les statistiques"], "valeurs": {}}
    rv = pd.Series(lr).rolling(24).std() * math.sqrt(24 * 365)
    vol_now = float(rv.iloc[-1])
    rank = float((rv.dropna() < vol_now).mean()) if rv.notna().sum() > 50 else None
    obs.append(f"volatilité annualisée (24 h) : {vol_now * 100:.0f} %"
               + (f", plus haute que {rank * 100:.0f} % de son propre historique chargé" if rank is not None else ""))
    z = ind.zscore(c, 48)[-1]
    if np.isfinite(z):
        obs.append(f"écart à la moyenne 48 h : {z:+.1f} écart-type")
    n = len(lr)
    rho = float(np.corrcoef(lr[:-1], lr[1:])[0, 1]) if n > 30 else float("nan")
    seuil = 2 / math.sqrt(n)
    if np.isfinite(rho):
        if abs(rho) > seuil:
            obs.append(f"autocorrélation horaire {rho:+.2f} (significative au seuil ±{seuil:.2f}) : "
                       + ("les mouvements ont tendance à se prolonger" if rho > 0 else "les mouvements ont tendance à "
                          "se corriger"))
        else:
            obs.append(f"autocorrélation horaire {rho:+.2f}, non significative (seuil ±{seuil:.2f}) : pas de "
                       "mémoire exploitable")
    daily = pd.Series(c).iloc[::-24][::-1].pct_change().dropna().to_numpy()
    skew = kurt = None
    if len(daily) >= 10:
        skew = float(pd.Series(daily).skew())
        kurt = float(pd.Series(daily).kurt())
        if kurt > 3:
            obs.append(f"queues épaisses (aplatissement en excès {kurt:.1f}) : mouvements extrêmes plus fréquents "
                       "qu'une loi normale")
    cv = cvar(-lr) if len(lr) >= 50 else None
    if cv is not None:
        obs.append(f"perte horaire moyenne dans les 5 % pires heures : {cv * 100:.2f} %")
    dd = float(c[-1] / np.nanmax(c) - 1)
    obs.append(f"baisse depuis le plus haut de l'historique chargé : {dd * 100:.1f} %")
    if rank is not None and rank > 0.8 or dd < -0.25:
        lecture = DEF
    elif rank is not None and rank < 0.5 and dd > -0.10:
        lecture = FAV
    else:
        lecture = NEU
    return {"lecture": lecture, "constats": obs,
            "valeurs": {"volatilite_annualisee": _f(vol_now), "rang_volatilite": _f(rank, 3), "zscore48": _f(z, 2),
                        "autocorrelation_1h": _f(rho, 3), "seuil_autocorrelation": _f(seuil, 3),
                        "asymetrie_jour": _f(skew, 3), "aplatissement_jour": _f(kurt, 3), "cvar95_horaire": _f(cv, 5),
                        "baisse_depuis_plus_haut": _f(dd, 4)}}


def historique(df: pd.DataFrame, strategies: list[Any], rt_cost: float,
               trades: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """Historique PROPRE à la crypto : cycles complets passés de chaque stratégie (coûts déduits) et
    allers-retours de la simulation sur ce marché."""
    par: list[dict[str, Any]] = []
    actifs: list[str] = []
    for s in strategies:
        sig = s.signals(df)
        # PATCH 15 : cycles complets (règles du moteur), coût aller-retour ramené à la même hypothèse que `rt_cost`
        r = nets_cycle(df, sig, Regles(frais=max(0.0, rt_cost / 2 - 0.0015)))
        row: dict[str, Any] = {"strategie": s.name, "signaux": int(len(r)), "signal_actuel": bool(sig.entry[-1])}
        if len(r):
            row.update({"moyenne_nette": _f(np.mean(r), 5), "part_gagnante": _f(np.mean(r > 0), 3)})
        par.append(row)
        if sig.entry[-1]:
            actifs.append(s.name)
    obs: list[str] = []
    fiables = [x for x in par if x["signaux"] >= 20]
    for x in sorted(fiables, key=lambda x: -(x.get("moyenne_nette") or 0))[:2]:
        obs.append(f"{x['strategie']} : {x['signaux']} signaux passés sur cette crypto, résultat moyen "
                   f"{(x['moyenne_nette'] or 0) * 100:+.2f} % après frais ({(x['part_gagnante'] or 0) * 100:.0f} % gagnants)")
    tr = trades or []
    if tr:
        net = sum(float(t.get("net_pnl_eur", 0)) for t in tr)
        wins = sum(1 for t in tr if t.get("win"))
        obs.append(f"simulation : {len(tr)} aller(s)-retour(s) sur cette crypto, résultat net {net:+.2f} € fictifs, "
                   f"{wins} gagnant(s)")
    else:
        obs.append("simulation : aucune transaction terminée sur cette crypto")
    cur = [x for x in fiables if x["signal_actuel"]]
    if cur:
        lecture = FAV if any((x.get("moyenne_nette") or 0) > 0 for x in cur) else DEF
    elif fiables:
        lecture = NEU
    else:
        lecture = IND
        obs.append("moins de 20 signaux passés par stratégie : historique propre insuffisant")
    return {"lecture": lecture, "constats": obs, "strategies": par, "signaux_actuels": actifs}


def analyser(df: pd.DataFrame | None, strategies: list[Any], rt_cost: float,
             trades: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    if df is None or len(df) < MIN_BARS:
        return {"disponible": False, "raison": f"moins de {MIN_BARS} bougies horaires chargées"}
    out: dict[str, Any] = {"disponible": True, "bougie_ms": int(df.index[-1]) if len(df.index) else None,
           "technique": technique(df), "statistique": statistique(df),
           "historique": historique(df, strategies, rt_cost, trades)}
    lect = [out[k]["lecture"] for k in ("technique", "statistique", "historique")]
    if lect.count(FAV) >= 2 and DEF not in lect:
        syn = FAV
    elif lect.count(DEF) >= 2:
        syn = DEF
    else:
        syn = NEU if IND not in lect else IND
    out["synthese"] = {"lecture": syn, "note": "indication non calibrée, pas une probabilité ni une prévision ; "
                       "n'intervient pas dans les décisions actives"}
    return out

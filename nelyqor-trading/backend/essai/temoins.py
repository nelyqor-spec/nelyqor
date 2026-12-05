"""PATCH 16 — témoins de référence corrigés (recherche N08 du 5 décembre).

Le « achat_conservation_univers_egal » publié par scripts/recherche_patch15.py calcule
``(1 + moyenne des rendements).cumprod()`` : c'est un RÉÉQUILIBRAGE QUOTIDIEN À POIDS ÉGAUX SANS FRAIS, pas un
achat-conservation. Selon la trajectoire il est trop favorable ou trop défavorable (retour au départ : 156,25 contre 100 ;
tendance : 225 contre 250). On fournit ici les deux témoins distincts, avec frais explicites.
"""
from __future__ import annotations

import numpy as np
import pandas as pd


def achat_conservation_quantites_fixes(closes: pd.DataFrame, capital: float = 1.0, frais: float = 0.0
                                       ) -> pd.Series:
    """Achat à parts égales, à la première ligne, des seuls marchés cotés à cette date ; quantités fixes ensuite.
    Frais d'achat déduits au départ ; la valeur finale inclut les frais de liquidation (dernier point seulement).
    Un prix manquant reprend la dernière valeur connue (valorisation, jamais de transaction inventée)."""
    c = closes.ffill()
    present = [m for m in c.columns if np.isfinite(c[m].iloc[0]) and c[m].iloc[0] > 0]
    if not present:
        return pd.Series(dtype=float)
    q = {m: capital / len(present) * (1 - frais) / float(c[m].iloc[0]) for m in present}
    v = sum(c[m] * q[m] for m in present)
    v = v.astype(float)
    v.iloc[-1] = v.iloc[-1] * (1 - frais)
    return v


def reequilibre_poids_egaux(closes: pd.DataFrame, capital: float = 1.0, cout: float = 0.0) -> pd.Series:
    """Rééquilibrage à chaque ligne vers des poids égaux (marchés cotés sur les deux lignes), coût ``cout`` appliqué
    au notionnel échangé. Avec ``cout=0`` on retrouve EXACTEMENT le témoin historique mal nommé."""
    r = closes.pct_change()
    vals = [capital]
    w_prev: pd.Series | None = None
    for t in range(1, len(closes)):
        rt = r.iloc[t].dropna()
        if not len(rt):
            vals.append(vals[-1])
            continue
        w = pd.Series(1 / len(rt), index=rt.index)
        tourn = 0.0
        if cout and w_prev is not None:
            tourn = float((w - w_prev.reindex(w.index).fillna(0)).abs().sum())
        elif cout:
            tourn = 1.0
        v = vals[-1] * (1 - cout * tourn) * (1 + float((w * rt).sum()))
        wn = w * (1 + rt)
        w_prev = wn / wn.sum()
        vals.append(v)
    return pd.Series(vals, index=closes.index, dtype=float)

"""PATCH 20 — régime de marché pour la SÉLECTION des stratégies professionnelles expérimentales (laboratoire).

Cinq régimes (plus « indéterminé ») calculés sur les bougies 1 h CLÔTURÉES, puis reportés sur l'unité de base (15 min ou
1 h) à partir de la clôture de la bougie horaire seulement (aucune donnée future) :
- volatilite_excessive : volatilité réalisée 24 h > 2 × sa médiane des 500 heures PRÉCÉDENTES, ou variation horaire
  > 6 écarts-types récents ;
- compression : largeur relative des bandes de Bollinger (20, 2) sous son 20e centile des 500 heures précédentes et
  ADX < 25 ;
- haussier : EMA 50 > EMA 200, ADX > 20 et clôture > EMA 50 ;
- baissier : EMA 50 < EMA 200, ADX > 20 et clôture < EMA 50 ;
- consolidation : ADX ≤ 20 (hors compression) ;
- indetermine : historique insuffisant ou cas mixtes.
Le module `backend/models/regime.py` (gelé) n'est pas modifié ; ses seuils (ADX 20, volatilité × 2) sont repris.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from ..features import indicators as ind

HEURE_MS = 3_600_000
REGIMES = ("haussier", "baissier", "consolidation", "compression", "volatilite_excessive", "indetermine")


def pas_base(df: pd.DataFrame) -> int:
    """Pas de la grille (ms) : écart médian entre bougies consécutives."""
    d = np.diff(df.index.to_numpy(dtype=np.int64))
    return int(np.median(d)) if len(d) else HEURE_MS


def superieur(df: pd.DataFrame, tf_ms: int, pas_ms: int | None = None) -> pd.DataFrame:
    """Bougies d'unité supérieure (OHLCV) indexées par leur heure de CLÔTURE (ms) : une bougie n'est connue qu'une fois
    sa dernière sous-bougie clôturée. Bougies incomplètes (trous) conservées, jamais complétées."""
    pas = pas_ms or pas_base(df)
    if tf_ms <= pas:
        out = df[["open", "high", "low", "close", "volume"]].copy()
        out.index = df.index.to_numpy(dtype=np.int64) + pas
        return out
    g = df.groupby(df.index.to_numpy(dtype=np.int64) // tf_ms)
    out = pd.DataFrame({"open": g["open"].first(), "high": g["high"].max(), "low": g["low"].min(),
                        "close": g["close"].last(), "volume": g["volume"].sum()})
    out.index = (out.index.to_numpy(dtype=np.int64) + 1) * tf_ms
    return out


def vers_base(valeurs: np.ndarray | pd.Series, fins: np.ndarray, idx: np.ndarray, pas_ms: int) -> np.ndarray:
    """Valeur de la dernière bougie supérieure CLÔTURÉE au moment de la clôture de chaque bougie de base."""
    v = np.asarray(valeurs)
    pos = np.searchsorted(np.asarray(fins, dtype=np.int64), np.asarray(idx, dtype=np.int64) + pas_ms, side="right") - 1
    ok = pos >= 0
    out: np.ndarray
    if v.dtype == object:
        out = np.full(len(idx), "indetermine", dtype=object)
    else:
        out = np.full(len(idx), np.nan)
    out[ok] = v[pos[ok]]
    return out


def regime_horaire(h1: pd.DataFrame) -> np.ndarray:
    c, h, lo = (h1[k].to_numpy(dtype=float) for k in ("close", "high", "low"))
    ef, es = ind.ema(c, 50), ind.ema(c, 200)
    a = ind.adx(h, lo, c)
    vol = ind.realized_vol(c, 24)
    vol_ref = pd.Series(vol).shift(1).rolling(500, min_periods=100).median().to_numpy()
    r = ind.log_returns(c)
    r_ref = pd.Series(r).shift(1).rolling(200, min_periods=50).std().to_numpy()
    lo_b, m, hi_b = ind.bollinger(c, 20, 2.0)
    with np.errstate(invalid="ignore", divide="ignore"):
        bbw = (hi_b - lo_b) / m
    q20 = pd.Series(bbw).shift(1).rolling(500, min_periods=100).quantile(0.20).to_numpy()
    out = np.full(len(c), "indetermine", dtype=object)
    with np.errstate(invalid="ignore"):
        out[a <= 20] = "consolidation"
        out[(ef > es) & (a > 20) & (c > ef)] = "haussier"
        out[(ef < es) & (a > 20) & (c < ef)] = "baissier"
        out[(bbw < q20) & (a < 25)] = "compression"
        out[(vol > 2.0 * vol_ref) | (np.abs(r) > 6 * r_ref)] = "volatilite_excessive"
    out[np.isnan(es) | np.isnan(a) | np.isnan(q20)] = "indetermine"
    return out


def regime_marche(df: pd.DataFrame, pas_ms: int | None = None) -> np.ndarray:
    """Régime connu à la clôture de chaque bougie de base (unité ≤ 1 h)."""
    pas = pas_ms or pas_base(df)
    h1 = superieur(df, HEURE_MS, pas)
    return vers_base(regime_horaire(h1), h1.index.to_numpy(dtype=np.int64), df.index.to_numpy(dtype=np.int64), pas)

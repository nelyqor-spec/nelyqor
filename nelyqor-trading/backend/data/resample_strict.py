"""Agrégation stricte du laboratoire ; ne modifie pas les générations gelées."""
from __future__ import annotations

import numpy as np
import pandas as pd


def resample_ohlc_strict(df: pd.DataFrame, rule: str, *, pas_source_ms: int) -> pd.DataFrame:
    """Utilise un pas source fixé avant d'observer les données."""
    taille_ms = pd.Timedelta(rule) // pd.Timedelta(milliseconds=1)
    if pas_source_ms <= 0 or taille_ms <= 0 or taille_ms % pas_source_ms:
        raise ValueError("unité agrégée non multiple du pas source")
    if not pd.api.types.is_integer_dtype(df.index.dtype):
        raise ValueError("index source entier en millisecondes requis")
    ts = df.index.to_numpy(dtype=np.int64)
    if np.any(np.diff(ts) <= 0) or np.any(ts % pas_source_ms != 0):
        raise ValueError("grille source non alignée ou timestamps non uniques/croissants")
    expected = taille_ms // pas_source_ms
    if not len(df):
        return df.copy()
    idx = pd.to_datetime(df.index, unit="ms", utc=True)
    d = df[["open", "high", "low", "close", "volume"]].set_axis(idx)
    agg = d.resample(rule, label="left", closed="left").agg(
        {"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"})
    counts = d.notna().all(axis=1).resample(rule, label="left", closed="left").sum()
    agg[counts != expected] = np.nan
    # unité explicite : pandas 3 stocke en microsecondes (diviser par 10**6 donnait des SECONDES — défaut phase 2)
    agg.index = pd.Index(agg.index.as_unit("ms").astype("int64"), dtype="int64")
    agg.attrs = dict(df.attrs)
    return agg

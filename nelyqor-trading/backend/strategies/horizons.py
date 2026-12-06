"""PATCH 15 — architecture par HORIZONS (court, moyen, long terme).

Chaque horizon est un module autonome avec SES données (unité de bougie), SES règles d'entrée, de sortie, de risque et
de validation : ce ne sont pas les stratégies horaires d'origine re-paramétrées. Les règles d'exécution (latence,
frais, écart, glissement, stop, durée minimale, renouvellement) sont celles de `cycle.Regles`, identiques dans le
laboratoire et dans le moteur.

ÉTAT : ces stratégies sont en OBSERVATION. Elles ne sont pas branchées sur le moteur : leur activation exige (1) une
validation indépendante sur la période finale réservée du laboratoire (scripts/etude_patch15.py) et (2) l'autorisation
explicite du propriétaire. Aucune activation automatique.

Toutes les fonctions sont CAUSALES : la valeur à l'indice t n'utilise que les bougies <= t. Les comparaisons avec NaN
(avant la cotation, trous de données) donnent FAUX : aucun signal n'est produit sur une donnée absente.
"""
from __future__ import annotations

import warnings
from collections.abc import Callable
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from ..features.indicators import adx, atr, ema, rel_volume, rsi, sma, zscore
from .base import Signals
from .cycle import Regles


def _haut(x: np.ndarray, n: int) -> np.ndarray:
    """Plus haut des n bougies PRÉCÉDENTES (exclut la bougie courante)."""
    return pd.Series(x).rolling(n, min_periods=n).max().shift(1).to_numpy()


def _bas(x: np.ndarray, n: int) -> np.ndarray:
    return pd.Series(x).rolling(n, min_periods=n).min().shift(1).to_numpy()


def _cols(df: pd.DataFrame) -> tuple[np.ndarray, ...]:
    return tuple(df[k].to_numpy(dtype=float) for k in ("open", "high", "low", "close", "volume"))


def _sig(entry: np.ndarray, exit_: np.ndarray, force: np.ndarray, max_bars: int) -> Signals:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        return Signals(np.nan_to_num(entry.astype(float), nan=0).astype(bool),
                       np.nan_to_num(exit_.astype(float), nan=0).astype(bool),
                       np.clip(np.nan_to_num(force, nan=0.0), 0, 1), int(max_bars))


# ---------------------------------------------------------------------------------------------------- court terme
# Bougies 15 min. Mouvements de quelques heures ; le coût aller-retour (≈ 0,8 %) est élevé face aux variations : une
# règle n'est retenue que si son mouvement moyen le couvre largement (vérifié par le laboratoire, jamais supposé).

def court_cassure_volume(df: pd.DataFrame) -> Signals:
    """Cassure CONFIRMÉE du plus haut de 4 h, clôture dans le tiers haut de la bougie, volume ≥ 2× la normale."""
    o, h, lo, c, v = _cols(df)
    with np.errstate(invalid="ignore", divide="ignore"):
        hh, rv = _haut(h, 16), rel_volume(v, 96)
        pos = (c - lo) / (h - lo)
        entry = (c > hh) & (rv >= 2.0) & (pos >= 2 / 3) & (c > ema(c, 96))
        exit_ = c < ema(c, 20)
        return _sig(entry, exit_, (rv - 1) / 3, 16)


def court_rebond_support(df: pd.DataFrame) -> Signals:
    """Rebond sur le plus bas de 24 h : mèche sous le support, clôture revenue au-dessus, bougie haussière, RSI < 40."""
    o, h, lo, c, v = _cols(df)
    with np.errstate(invalid="ignore"):
        sup = _bas(lo, 96)
        r = rsi(c, 14)
        entry = (lo <= sup * 1.001) & (c > sup) & (c > o) & (r < 40) & (rel_volume(v, 96) >= 1.2)
        exit_ = (c < sup) | (r > 65)
        return _sig(entry, exit_, (40 - r) / 20, 16)


def court_volume_soutenu(df: pd.DataFrame) -> Signals:
    """Hausse soutenue par le volume : 3 bougies haussières consécutives à volume croissant au-dessus de la VWAP 24 h."""
    o, h, lo, c, v = _cols(df)
    with np.errstate(invalid="ignore", divide="ignore"):
        hausse = (c > o)
        trois = hausse & np.roll(hausse, 1) & np.roll(hausse, 2)
        vcroit = (v > np.roll(v, 1)) & (np.roll(v, 1) > np.roll(v, 2))
        vw = pd.Series(c * v).rolling(96, min_periods=96).sum().to_numpy() / pd.Series(v).rolling(96, min_periods=96).sum().to_numpy()
        trois[:2] = False
        entry = trois & vcroit & (c > vw) & (rel_volume(v, 96) >= 1.5)
        # À la première bougie, aucun volume précédent : np.roll relirait la fin.
        volume_precedent = pd.Series(v).shift(1).to_numpy()
        exit_ = (c < vw) | ((c < o) & (v > volume_precedent))
        return _sig(entry, exit_, rel_volume(v, 96) / 4, 12)


# ---------------------------------------------------------------------------------------------------- moyen terme
# Bougies 1 h. Positions de quelques jours.

def moyen_reprise_correction(df: pd.DataFrame) -> Signals:
    """Reprise après correction DANS une tendance haussière : EMA 50 > EMA 200, repli vers l'EMA 50 (RSI 35–50 dans
    les 12 h), puis clôture au-dessus du plus haut de la bougie précédente."""
    o, h, lo, c, v = _cols(df)
    with np.errstate(invalid="ignore"):
        e50, e200, r = ema(c, 50), ema(c, 200), rsi(c, 14)
        repli = pd.Series((r < 50) & (r > 35) & (lo <= e50 * 1.005)).rolling(12, min_periods=1).max().to_numpy() > 0
        entry = (e50 > e200) & repli & (c > np.roll(h, 1)) & (c > e50)
        entry[:1] = False
        exit_ = (c < e200) | (r > 75)
        return _sig(entry, exit_, (e50 / e200 - 1) * 20, 72)


def moyen_continuation(df: pd.DataFrame) -> Signals:
    """Continuation de tendance : EMA 21 > 50 > 200, ADX > 22, nouveau plus haut de 48 h."""
    o, h, lo, c, v = _cols(df)
    with np.errstate(invalid="ignore"):
        e21, e50, e200, a = ema(c, 21), ema(c, 50), ema(c, 200), adx(h, lo, c, 14)
        entry = (e21 > e50) & (e50 > e200) & (a > 22) & (c > _haut(h, 48))
        exit_ = c < e50
        return _sig(entry, exit_, (a - 20) / 30, 96)


def moyen_retour_moyenne_range(df: pd.DataFrame) -> Signals:
    """Retour à la moyenne en RANGE seulement (ADX < 18) : z-score 48 h < −2 ; sortie au retour à la moyenne."""
    o, h, lo, c, v = _cols(df)
    with np.errstate(invalid="ignore"):
        z, a = zscore(c, 48), adx(h, lo, c, 14)
        entry = (a < 18) & (z < -2.0) & (c > o)
        exit_ = (z > 0) | (a > 25)
        return _sig(entry, exit_, -z / 4, 48)


# ---------------------------------------------------------------------------------------------------- long terme
# Bougies 1 jour (historique complet depuis la première cotation). Positions de plusieurs semaines.

def long_cassure(df: pd.DataFrame) -> Signals:
    """Cassure confirmée du plus haut de 55 jours (au-dessus de la SMA 100) ; sortie sous le plus bas de 20 jours."""
    o, h, lo, c, v = _cols(df)
    with np.errstate(invalid="ignore"):
        entry = (c > _haut(h, 55)) & (c > sma(c, 100))
        exit_ = c < _bas(lo, 20)
        return _sig(entry, exit_, (c / sma(c, 100) - 1), 90)


def long_accumulation(df: pd.DataFrame) -> Signals:
    """Accumulation : volatilité 30 j dans le quart le plus bas de l'année, volume 10 j > volume 60 j, clôture
    au-dessus de la SMA 50 (sortie de la zone de compression par le haut)."""
    o, h, lo, c, v = _cols(df)
    with np.errstate(invalid="ignore", divide="ignore"):
        ret = np.diff(np.log(c), prepend=np.nan)
        vol30 = pd.Series(ret).rolling(30, min_periods=30).std().to_numpy()
        q25 = pd.Series(vol30).rolling(365, min_periods=180).quantile(0.25).to_numpy()
        compression = pd.Series(vol30 <= q25).rolling(10, min_periods=1).max().to_numpy() > 0
        entry = compression & (sma(v, 10) > sma(v, 60)) & (c > sma(c, 50)) & (c > _haut(h, 20))
        exit_ = c < sma(c, 50)
        return _sig(entry, exit_, sma(v, 10) / sma(v, 60) - 1, 90)


def long_retournement(df: pd.DataFrame) -> Signals:
    """Retournement confirmé : après au moins 30 jours sous la SMA 50, plus bas ascendant et clôture repassée au-dessus
    de la SMA 50 deux jours de suite."""
    o, h, lo, c, v = _cols(df)
    with np.errstate(invalid="ignore"):
        s50 = sma(c, 50)
        dessous = pd.Series(c < s50).rolling(30, min_periods=30).sum().shift(2).to_numpy() >= 25
        dessus2 = (c > s50) & (np.roll(c, 1) > np.roll(s50, 1))
        dessus2[:1] = False
        plus_bas_asc = _bas(lo, 10) > _bas(lo, 40)
        entry = dessous & dessus2 & plus_bas_asc
        exit_ = c < s50 * 0.97
        return _sig(entry, exit_, (c / s50 - 1) * 5, 120)


@dataclass(frozen=True)
class Horizon:
    nom: str
    unite: str                      # unité des bougies évaluées
    source: str                     # intervalle téléchargé ; agrégé causalement vers `unite` si différent
    ms_barre: int
    regles: Regles
    strategies: dict[str, Callable[[pd.DataFrame], Signals]] = field(default_factory=dict)
    min_cycles: int = 20            # même exigence minimale pour tous les horizons (jamais abaissée)
    description: str = ""


H_MS = 3_600_000
HORIZONS: dict[str, Horizon] = {
    "court": Horizon("court terme", "15m", "15m", H_MS // 4, Regles(stop_atr=2.0, min_hold=2),
                     {"court_cassure_volume": court_cassure_volume, "court_rebond_support": court_rebond_support,
                      "court_volume_soutenu": court_volume_soutenu},
                     description="quelques heures ; bougies 15 min ; frais élevés relativement aux mouvements"),
    "moyen": Horizon("moyen terme", "1h", "1h", H_MS, Regles(stop_atr=2.5, min_hold=3),
                     {"moyen_reprise_correction": moyen_reprise_correction, "moyen_continuation": moyen_continuation,
                      "moyen_retour_moyenne_range": moyen_retour_moyenne_range},
                     description="quelques jours ; bougies 1 h"),
    "long": Horizon("long terme", "1d", "1d", 24 * H_MS, Regles(stop_atr=3.0, min_hold=2),
                    {"long_cassure": long_cassure, "long_accumulation": long_accumulation,
                     "long_retournement": long_retournement},
                    description="plusieurs semaines ; bougies 1 j de Bitvavo (historique depuis la cotation)"),
}

# Stratégies AUTORISÉES par le propriétaire après validation indépendante. VIDE : aucune n'est active.
STRATEGIES_AUTORISEES: frozenset[str] = frozenset()


def atr_de(df: pd.DataFrame) -> np.ndarray:
    return atr(df["high"].to_numpy(float), df["low"].to_numpy(float), df["close"].to_numpy(float))

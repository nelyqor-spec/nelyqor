"""PATCH 19 — stratégie EXPÉRIMENTALE de cassure de la bande de Bollinger supérieure (achat au comptant seulement).

DÉSACTIVÉE PAR DEFAUT. Réservée au laboratoire (backtest) et, après validation et autorisation explicite du
propriétaire, à la simulation : elle n'est jamais ajoutée à la liste des stratégies du moteur par ce module et ne
remplace aucune stratégie existante. Aucune vente à découvert.

Conventions (explicites) :
- bandes calculées sur les CLÔTURES des `n` dernières bougies CLÔTURÉES (bougie t incluse, connue à sa clôture) ;
- moyenne centrale : moyenne arithmétique simple (SMA) ;
- écart-type : écart-type de POPULATION (ddof = 0), convention d'origine de John Bollinger ; bandes = SMA ± k × écart-type ;
- signal d'entrée à la clôture de t : clôture(t) > bande haute(t) ET clôture(t−1) ≤ bande haute(t−1) ;
  exécution au plus tôt à l'OUVERTURE de t + 1 (latence du simulateur `cycle.simuler`) ;
- aucun signal si la fenêtre (n + 1 bougies, ou celle de la pente) contient une valeur manquante ou une RUPTURE de la
  grille temporelle (bougie absente) : les données ne sont jamais interpolées ;
- filtre facultatif « moyenne montante » : SMA(t) > SMA(t − pente_n), testé SÉPARÉMENT ;
- sorties de thèse (au choix, comparées par l'étude) : aucune (stop seulement), retour CONFIRMÉ sous la moyenne
  centrale (deux clôtures consécutives), cassure baissière (clôture sous la bande basse), RSI(14) repassant sous 50,
  MACD(12, 26, 9) repassant sous sa ligne de signal. RSI et MACD sont des variantes COMPLÉMENTAIRES évaluées, pas des
  règles retenues.
Les paramètres (20, 2, ATR…) sont des HYPOTHÈSES expérimentales, pas des réglages validés.
"""
from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

from ..features import indicators as ind
from .base import Signals, Strategy

ACTIVE_PAR_DEFAUT = False
SORTIES = ("aucune", "sma_confirmee", "cassure_baissiere", "rsi", "macd")
DEFAUTS: dict[str, Any] = {"n": 20, "k": 2.0, "pente_n": 0, "sortie": "sma_confirmee", "max_bars": 240,
                           "pas_ms": 3_600_000}


def bandes(close: np.ndarray, n: int, k: float) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """(basse, moyenne, haute) ; écart-type de POPULATION (ddof = 0) ; NaN tant que n clôtures ne sont pas connues."""
    s = pd.Series(close)
    m = s.rolling(n, min_periods=n).mean().to_numpy()
    sd = s.rolling(n, min_periods=n).std(ddof=0).to_numpy()
    return m - k * sd, m, m + k * sd


def fenetre_continue(index: pd.Index, close: np.ndarray, n: int, pas_ms: int | None) -> np.ndarray:
    """True à t si les n dernières bougies (t − n + 1 … t) existent toutes, sans trou ni valeur manquante."""
    ok = np.isfinite(close).astype(float)
    if pas_ms and pd.api.types.is_integer_dtype(index.dtype) and len(index) > 1:
        d = np.diff(index.to_numpy(dtype=np.int64), prepend=int(index[0]) - pas_ms)
        ok = ok * (d == pas_ms)
    # somme glissante : n positions valides ; l'écart avec la bougie précédant la fenêtre est AUSSI exigé (prudent)
    s = pd.Series(ok).rolling(n, min_periods=n).sum().to_numpy()
    return np.nan_to_num(s) >= n


class BollingerCassure(Strategy):
    name = "bollinger_experimental"

    def __init__(self, params: dict[str, Any] | None = None) -> None:
        p = {**DEFAUTS, **(params or {})}
        if p["sortie"] not in SORTIES:
            raise ValueError(f"sortie inconnue : {p['sortie']}")
        super().__init__(p)

    def signals(self, df: pd.DataFrame) -> Signals:
        c = df["close"].to_numpy(dtype=float)
        n, k, pente_n = int(self.p["n"]), float(self.p["k"]), int(self.p["pente_n"])
        lo_b, m, hi_b = bandes(c, n, k)
        prev_c, prev_hi = np.roll(c, 1), np.roll(hi_b, 1)
        prev_c[0] = prev_hi[0] = np.nan
        with np.errstate(invalid="ignore"):
            entry = (c > hi_b) & (prev_c <= prev_hi)
        besoin = n + 1 + max(0, pente_n)
        entry &= fenetre_continue(df.index, c, besoin, self.p.get("pas_ms"))
        if pente_n > 0:
            m_avant = np.roll(m, pente_n)
            m_avant[:pente_n] = np.nan
            with np.errstate(invalid="ignore"):
                entry &= m > m_avant
        sortie = self.p["sortie"]
        exit_ = np.zeros(len(c), dtype=bool)
        with np.errstate(invalid="ignore"):
            if sortie == "sma_confirmee":
                sous = c < m
                exit_ = sous & np.roll(sous, 1)
                exit_[0] = False
            elif sortie == "cassure_baissiere":
                exit_ = c < lo_b
            elif sortie == "rsi":
                r = ind.rsi(c, 14)
                exit_ = (r < 50) & (np.roll(r, 1) >= 50)
                exit_[0] = False
            elif sortie == "macd":
                mc, sg, _ = ind.macd(c)
                exit_ = (mc < sg) & (np.roll(mc, 1) >= np.roll(sg, 1))
                exit_[0] = False
        with np.errstate(invalid="ignore", divide="ignore"):
            force = np.clip(np.nan_to_num((c - hi_b) / (hi_b - m)), 0, 1)
        return Signals(np.nan_to_num(entry).astype(bool), np.nan_to_num(exit_).astype(bool), force,
                       int(self.p["max_bars"]))

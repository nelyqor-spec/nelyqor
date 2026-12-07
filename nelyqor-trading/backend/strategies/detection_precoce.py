"""PATCH 25 — DÉTECTION PRÉCOCE multi-horizons (LABORATOIRE ; désactivée, jamais branchée au moteur sans validation
et autorisation du propriétaire).

Constat : les six stratégies principales (`base.py`, figé) décident sur des bougies d'une heure (série glissante
recalculée toutes les 5 min depuis le patch 23). Une hausse rapide (quelques dizaines de minutes) est souvent terminée
avant qu'un signal horaire n'apparaisse, ou n'en produit aucun (canaux de 48 h, moyennes 50/200, chute de 12 %…).

Trois règles PRÉ-ENREGISTRÉES (paramètres fixés avant toute mesure, non optimisés), lues sur des bougies de 15 min
et confirmées sur plusieurs horizons (15 min, 30 min, 1 h, 4 h, à partir des seules bougies de 15 min clôturées) :

- `acceleration`        : accélération PROGRESSIVE du prix (rendements 15 min < 30 min < 1 h, tous normalisés par la
                          volatilité), volume en hausse, cassure du plus haut des 4 dernières heures, au-dessus de la
                          tendance longue, et (si la référence BTC est fournie) momentum RELATIF au marché positif ;
- `reprise_consolidation`: compression de volatilité (largeur de Bollinger dans son quintile bas) puis sortie par le
                          haut du range avec volume ;
- `retournement_precoce`: RSI 15 min sorti de la survente, plus bas ascendant, clôtures dans le haut de la bougie
                          (PRESSION ACHETEUSE approchée par la position de la clôture : le sens des transactions n'est
                          pas disponible dans l'historique de bougies — jamais inventé).

Sortie : essoufflement (clôture sous sa moyenne exponentielle 9 en baisse) ou retournement de l'élan 1 h ; durée
maximale 48 bougies (12 h). Aucune donnée future : la valeur à t n'utilise que les bougies ≤ t, exécution à t + 1.
"""
from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

from ..features import indicators as ind
from .base import Signals, Strategy

HORIZONS = {"15m": 1, "30m": 2, "1h": 4, "4h": 16}     # en bougies de 15 min
PARAMS: dict[str, Any] = {"vol_n": 96, "z_15m": 0.5, "z_30m": 1.0, "z_1h": 1.5, "rv_min": 1.5, "resistance": 16,
                          "tendance": 200, "largeur_q": 0.20, "range_n": 16, "rsi_bas": 30.0, "rsi_reprise": 40.0,
                          "clv_min": 0.7, "max_bars": 48}


def _z(c: np.ndarray, n: int, vol: np.ndarray) -> np.ndarray:
    r = pd.Series(np.log(c)).diff(n).to_numpy()
    with np.errstate(invalid="ignore", divide="ignore"):
        return r / (vol * np.sqrt(n))


def _sortie(c: np.ndarray, vol: np.ndarray) -> np.ndarray:
    e9 = ind.ema(c, 9)
    essouffle = (c < e9) & (np.r_[np.nan, np.diff(e9)] <= 0)
    return np.nan_to_num(essouffle | (_z(c, 4, vol) < -1.0), nan=0).astype(bool)


class _Precoce(Strategy):
    def __init__(self, params: dict[str, Any] | None = None) -> None:
        super().__init__({**PARAMS, **(params or {})})

    def _base(self, df: pd.DataFrame) -> tuple[np.ndarray, ...]:
        c, h, lo, v = self._arr(df)
        vol = ind.realized_vol(c, int(self.p["vol_n"]))
        return c, h, lo, v, vol


class Acceleration(_Precoce):
    name = "acceleration"

    def signals(self, df: pd.DataFrame) -> Signals:
        p = self.p
        c, h, lo, v, vol = self._base(df)
        z1, z2, z4 = _z(c, 1, vol), _z(c, 2, vol), _z(c, 4, vol)
        rv = pd.Series(v).rolling(4).sum().to_numpy() / (pd.Series(v).shift(4).rolling(int(p["vol_n"])).mean()
                                                         .replace(0, np.nan).to_numpy() * 4)
        res = pd.Series(h).shift(1).rolling(int(p["resistance"])).max().to_numpy()
        tend = c > ind.ema(c, int(p["tendance"]))
        ok = (z1 > p["z_15m"]) & (z2 > p["z_30m"]) & (z4 > p["z_1h"]) & (z1 < z2) & (z2 < z4)
        ok &= (rv > p["rv_min"]) & (c > res) & tend
        if "bench_close" in df.columns:
            b = df["bench_close"].to_numpy(dtype=float)
            rel = pd.Series(np.log(c)).diff(4).to_numpy() - pd.Series(np.log(b)).diff(4).to_numpy()
            ok &= rel > 0
        return Signals(np.nan_to_num(ok, nan=0).astype(bool), _sortie(c, vol),
                       np.clip(np.nan_to_num(z4 / 3), 0, 1), int(p["max_bars"]))


class RepriseConsolidation(_Precoce):
    name = "reprise_consolidation"

    def signals(self, df: pd.DataFrame) -> Signals:
        p = self.p
        c, h, lo, v, vol = self._base(df)
        dn, mid, up = ind.bollinger(c, 20, 2.0)
        with np.errstate(invalid="ignore", divide="ignore"):
            larg = (up - dn) / mid
        q = pd.Series(larg).shift(1).rolling(200, min_periods=100).quantile(float(p["largeur_q"])).to_numpy()
        comprime = pd.Series(larg <= q).shift(1).rolling(8).max().to_numpy() > 0
        haut = pd.Series(h).shift(1).rolling(int(p["range_n"])).max().to_numpy()
        rv = ind.rel_volume(v, int(p["vol_n"]))
        ok = comprime & (c > haut) & (rv > 1.3) & (_z(c, 4, vol) > 0)
        return Signals(np.nan_to_num(ok, nan=0).astype(bool), _sortie(c, vol),
                       np.clip(np.nan_to_num(rv / 3), 0, 1), int(p["max_bars"]))


class RetournementPrecoce(_Precoce):
    name = "retournement_precoce"

    def signals(self, df: pd.DataFrame) -> Signals:
        p = self.p
        c, h, lo, v, vol = self._base(df)
        r = ind.rsi(c, 14)
        survente = pd.Series(r < p["rsi_bas"]).rolling(8).max().to_numpy() > 0
        reprise = (r > p["rsi_reprise"]) & (np.r_[np.nan, r[:-1]] <= p["rsi_reprise"])
        bas_recent = pd.Series(lo).rolling(4).min().to_numpy()
        bas_avant = pd.Series(lo).shift(4).rolling(4).min().to_numpy()
        with np.errstate(invalid="ignore", divide="ignore"):
            clv = (c - lo) / (h - lo)
        pression = (clv > p["clv_min"]) & (np.r_[np.nan, clv[:-1]] > p["clv_min"])
        ok = survente & reprise & (bas_recent > bas_avant) & pression & (_z(c, 1, vol) > 0) & (_z(c, 2, vol) > 0)
        return Signals(np.nan_to_num(ok, nan=0).astype(bool), _sortie(c, vol),
                       np.clip(np.nan_to_num((r - 30) / 40), 0, 1), int(p["max_bars"]))


STRATEGIES_PRECOCES: dict[str, type[_Precoce]] = {c.name: c for c in (Acceleration, RepriseConsolidation,
                                                                      RetournementPrecoce)}
ACTIVES_PAR_DEFAUT: frozenset[str] = frozenset()      # laboratoire : aucune n'est active dans le moteur

__all__ = ["ACTIVES_PAR_DEFAUT", "HORIZONS", "PARAMS", "STRATEGIES_PRECOCES", "Acceleration", "RepriseConsolidation",
           "RetournementPrecoce"]

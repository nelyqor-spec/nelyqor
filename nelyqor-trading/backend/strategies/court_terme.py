"""PATCH 5 — stratégies CANDIDATES sur plusieurs unités de temps (5, 15, 30 min) avec contexte 1 h et 4 h.

Toutes sont CAUSALES : la décision à la clôture de la bougie t n'utilise que des bougies clôturées <= t. Le contexte
des unités supérieures (1 h, 4 h) est reconstruit à partir des seules bougies supérieures TERMINÉES (une bougie 1 h
n'est connue qu'à sa clôture), puis reporté sur l'unité de base — jamais la bougie supérieure en cours.

Ce sont des CANDIDATES : elles ne sont pas dans le moteur actif tant que le laboratoire ne les a pas validées sur
données inédites, frais (0,25 % par exécution), écart et glissement compris (scripts/etude_court_terme.py).

Règles communes (fixées a priori, aucune optimisation) :
- une forte baisse n'est JAMAIS un signal en soi : il faut un RETOURNEMENT confirmé (clôture au-dessus du plus haut de
  la bougie précédente, volume anormal) et un contexte 4 h qui n'est pas en chute ;
- le gain potentiel visé (objectif en ATR) doit couvrir au moins 3 fois le coût aller-retour estimé ;
- sorties propres à chaque stratégie : stop et objectif en ATR, durée maximale de détention.
"""
from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

from ..features import indicators as ind
from ..models.regime import classify_regime
from .base import Signals, Strategy

MIN_MS = 60_000
COUT_ALLER_RETOUR = 0.006  # 2 × 0,25 % de frais + écart et glissement (prudent)


def bougies_superieures(df: pd.DataFrame, minutes: int) -> pd.DataFrame:
    """Agrège en bougies de `minutes` (index en ms, début de bougie). Seules les bougies COMPLÈTES sont gardées."""
    step = minutes * MIN_MS
    base = int(df.index[1] - df.index[0]) if len(df) > 1 else step
    g = (df.index.to_numpy(dtype="int64") // step) * step
    agg = df.groupby(g).agg(open=("open", "first"), high=("high", "max"), low=("low", "min"), close=("close", "last"),
                            volume=("volume", "sum"), n=("close", "size"))
    agg = agg[agg["n"] >= step // base].drop(columns="n")
    agg.index = agg.index.astype("int64")
    return agg


def contexte(df: pd.DataFrame, minutes: int, valeurs: dict[str, Any]) -> dict[str, np.ndarray]:
    """Reporte des séries calculées sur l'unité supérieure vers l'unité de base, SANS anticipation : la valeur d'une
    bougie supérieure n'est disponible qu'à partir de sa clôture (début + durée)."""
    step = minutes * MIN_MS
    sup = bougies_superieures(df, minutes)
    out = {}
    dispo = sup.index.to_numpy(dtype="int64") + step  # instant de clôture de chaque bougie supérieure
    base_close = df.index.to_numpy(dtype="int64") + int(df.index[1] - df.index[0])  # clôture des bougies de base
    pos = np.searchsorted(dispo, base_close, side="right") - 1
    for k, f in valeurs.items():
        arr = f(sup) if callable(f) else f
        v = np.full(len(df), np.nan)
        ok = pos >= 0
        v[ok] = np.asarray(arr, dtype=float)[pos[ok]]
        out[k] = v
    return out


def _tendance(sup: pd.DataFrame) -> np.ndarray:
    c = sup["close"].to_numpy(float)
    e20, e50 = ind.ema(c, 20), ind.ema(c, 50)
    return np.where(np.isnan(e50), 0.0, np.sign(e20 - e50) + np.sign(pd.Series(e50).diff(3).to_numpy()))


def _regime_num(sup: pd.DataFrame) -> np.ndarray:
    code = {"haussier": 1.0, "baissier": -1.0, "lateral": 0.0, "volatil": 2.0, "anomalie": 3.0, "inconnu": np.nan}
    return np.array([code.get(str(x), np.nan) for x in classify_regime(sup, 20, 50, 24)])


class _CourtTerme(Strategy):
    """Base : unité de base (minutes), paramètres de sortie propres à la stratégie, contexte 1 h / 4 h."""
    minutes = 15
    sortie: dict[str, float] = {}

    def __init__(self, params: dict[str, Any] | None = None) -> None:
        super().__init__(params or {})

    def bt(self) -> dict[str, float]:
        """Paramètres de sortie pour le simulateur (stop ATR, objectif en R, suivi, durée minimale, attente)."""
        return dict(self.sortie)

    def _ctx(self, df: pd.DataFrame) -> dict[str, np.ndarray]:
        return contexte(df, 60, {"t1h": _tendance}) | contexte(df, 240, {"t4h": _tendance, "reg4h": _regime_num})

    def _couvre_couts(self, c: np.ndarray, atr: np.ndarray) -> np.ndarray:
        cible = self.sortie.get("take_profit_partial_r", 2.0) * self.sortie.get("atr_stop_mult", 2.0) * atr / c
        return np.nan_to_num(cible, nan=0) >= 3 * COUT_ALLER_RETOUR


class RebondConfirme(_CourtTerme):
    """Baisse d'au moins 3 ATR sur 24 bougies, puis retournement CONFIRMÉ (clôture > plus haut précédent, volume ≥ 1,5 ×
    sa moyenne), près d'un support (plus bas des 96 dernières bougies), contexte 4 h non baissier."""
    name = "rebond_confirme"
    minutes = 15
    sortie = {"atr_stop_mult": 1.5, "take_profit_partial_r": 2.0, "partial_fraction": 0.5, "atr_trail_mult": 2.0,
              "min_hold_bars": 2, "cooldown_bars": 8, "max_bars": 48}

    def signals(self, df: pd.DataFrame) -> Signals:
        c, h, lo, v = self._arr(df)
        atr = ind.atr(h, lo, c)
        drop = (pd.Series(h).rolling(24).max().to_numpy() - c) / np.where(atr > 0, atr, np.nan)
        rev = (c > np.roll(h, 1)) & (pd.Series(v).shift(1).rolling(48).mean().to_numpy() * 1.5 < v)
        support = pd.Series(lo).shift(1).rolling(96).min().to_numpy()
        pres = np.abs(np.minimum(lo, c) - support) <= 1.0 * atr
        ctx = self._ctx(df)
        ok = (np.nan_to_num(drop, nan=0) >= 3) & rev & np.nan_to_num(pres, nan=0).astype(bool) & \
            (np.nan_to_num(ctx["reg4h"], nan=-1) != -1) & (np.nan_to_num(ctx["t4h"], nan=-2) > -2)
        entry = ok & self._couvre_couts(c, atr)
        entry[0] = False
        ex = c < pd.Series(lo).shift(1).rolling(3).min().to_numpy()
        return Signals(entry, np.nan_to_num(ex, nan=0).astype(bool), np.clip(np.nan_to_num(drop, nan=0) / 6, 0, 1),
                       int(self.sortie["max_bars"]))


class RepliHaussier(_CourtTerme):
    """Correction temporaire dans une tendance haussière : tendance 1 h et 4 h haussières, RSI(14) passé sous 40 puis
    remontant au-dessus, prix revenu près de la moyenne 20."""
    name = "repli_haussier"
    minutes = 15
    sortie = {"atr_stop_mult": 2.0, "take_profit_partial_r": 1.5, "partial_fraction": 0.5, "atr_trail_mult": 2.5,
              "min_hold_bars": 2, "cooldown_bars": 8, "max_bars": 64}

    def signals(self, df: pd.DataFrame) -> Signals:
        c, h, lo, _ = self._arr(df)
        atr = ind.atr(h, lo, c)
        r = ind.rsi(c)
        e20 = ind.ema(c, 20)
        ctx = self._ctx(df)
        tendance = (np.nan_to_num(ctx["t1h"], nan=0) >= 1) & (np.nan_to_num(ctx["t4h"], nan=0) >= 1)
        repli = (pd.Series(r).shift(1).rolling(6).min().to_numpy() < 40) & (r > 45)
        proche = np.abs(c - e20) <= 1.0 * atr
        entry = tendance & np.nan_to_num(repli, nan=0).astype(bool) & np.nan_to_num(proche, nan=0).astype(bool) & \
            self._couvre_couts(c, atr)
        ex = np.nan_to_num(ctx["t1h"], nan=0) < 0
        return Signals(entry, ex, np.clip((50 - np.nan_to_num(r, nan=50)) / 20 + 0.5, 0, 1), int(self.sortie["max_bars"]))


class FausseCassure(_CourtTerme):
    """Fausse cassure baissière : le plus bas casse le support des 48 dernières bougies, puis la clôture revient
    au-dessus du support dans la même bougie ou la suivante (piège vendeur), volume anormal, contexte 4 h non
    baissier."""
    name = "fausse_cassure"
    minutes = 15
    sortie = {"atr_stop_mult": 1.2, "take_profit_partial_r": 2.0, "partial_fraction": 0.5, "atr_trail_mult": 2.0,
              "min_hold_bars": 1, "cooldown_bars": 8, "max_bars": 32}

    def signals(self, df: pd.DataFrame) -> Signals:
        c, h, lo, v = self._arr(df)
        atr = ind.atr(h, lo, c)
        sup = pd.Series(lo).shift(2).rolling(48).min().to_numpy()
        casse = (lo < sup) | (np.roll(lo, 1) < sup)
        reprise = c > sup
        vol = pd.Series(v).shift(1).rolling(48).mean().to_numpy() * 1.3 < v
        ctx = self._ctx(df)
        entry = np.nan_to_num(casse & reprise & vol, nan=0).astype(bool) & \
            (np.nan_to_num(ctx["reg4h"], nan=-1) != -1) & self._couvre_couts(c, atr)
        entry[:2] = False
        ex = c < sup
        return Signals(entry, np.nan_to_num(ex, nan=0).astype(bool), np.full(len(c), 0.6), int(self.sortie["max_bars"]))


class CassureVolume(_CourtTerme):
    """Cassure d'une résistance (plus haut des 48 bougies) avec volume anormal (z-score > 2), dans un contexte 1 h et 4 h
    haussier ; une cassure sans volume est ignorée."""
    name = "cassure_volume"
    minutes = 15
    sortie = {"atr_stop_mult": 1.5, "take_profit_partial_r": 2.0, "partial_fraction": 0.5, "atr_trail_mult": 2.0,
              "min_hold_bars": 2, "cooldown_bars": 12, "max_bars": 48}

    def signals(self, df: pd.DataFrame) -> Signals:
        c, h, lo, v = self._arr(df)
        atr = ind.atr(h, lo, c)
        res = pd.Series(h).shift(1).rolling(48).max().to_numpy()
        lv = np.log1p(v)
        sd = pd.Series(lv).shift(1).rolling(96).std().to_numpy()
        with np.errstate(divide="ignore", invalid="ignore"):  # volume constant : z indéfini -> aucun signal
            z = (lv - pd.Series(lv).shift(1).rolling(96).mean().to_numpy()) / np.where(sd > 0, sd, np.nan)
        ctx = self._ctx(df)
        entry = np.nan_to_num((c > res) & (z > 2), nan=0).astype(bool) & \
            (np.nan_to_num(ctx["t1h"], nan=0) >= 1) & (np.nan_to_num(ctx["t4h"], nan=0) >= 1) & self._couvre_couts(c, atr)
        ex = c < pd.Series(lo).shift(1).rolling(6).min().to_numpy()
        return Signals(entry, np.nan_to_num(ex, nan=0).astype(bool), np.clip(np.nan_to_num(z, nan=0) / 4, 0, 1),
                       int(self.sortie["max_bars"]))


# Sélection selon le régime 4 h (adaptation au marché) : codes de _regime_num
#   1 haussier, -1 baissier, 0 stagnant (latéral), 2 fortement volatil, 3 anomalie
REGIMES_AUTORISES: dict[str, tuple[float, ...]] = {
    "rebond_confirme": (0.0, 1.0),          # rebond : marché stagnant ou haussier, jamais baissier / volatil
    "repli_haussier": (1.0,),               # correction dans une tendance : marché haussier seulement
    "fausse_cassure": (0.0, 1.0),           # piège vendeur : stagnant ou haussier
    "cassure_volume": (1.0, 2.0),           # cassure : haussier, ou volatil (expansion) avec volume
}


class SelonRegime(Strategy):
    """Enveloppe : n'autorise les entrées d'une stratégie que dans les régimes 4 h où elle est pertinente."""

    def __init__(self, inner: _CourtTerme) -> None:
        super().__init__({})
        self.inner = inner
        self.name = f"{inner.name}+regime"
        self.sortie = inner.sortie

    def bt(self) -> dict[str, float]:
        return self.inner.bt()

    def signals(self, df: pd.DataFrame) -> Signals:
        s = self.inner.signals(df)
        reg = contexte(df, 240, {"r": _regime_num})["r"]
        ok = np.isin(np.nan_to_num(reg, nan=99), REGIMES_AUTORISES.get(self.inner.name, ()))
        return Signals(s.entry & ok, s.exit, s.strength, s.max_bars)


def candidates() -> list[_CourtTerme]:
    return [RebondConfirme(), RepliHaussier(), FausseCassure(), CassureVolume()]

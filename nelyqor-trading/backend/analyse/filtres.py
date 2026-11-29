"""Filtres CANDIDATS dérivés des trois piliers. Ils ne peuvent que RETIRER des entrées (jamais en ajouter, jamais
modifier une sortie ni un stop) et sont tous CAUSAUX : la décision à la bougie t n'utilise que les bougies <= t.

Seuils FIXÉS À L'AVANCE (aucune optimisation sur les données du laboratoire) :
- `technique`    : pas d'entrée en tendance baissière alignée (clôture < moyenne 50 h < moyenne 200 h) ;
- `statistique`  : pas d'entrée quand la volatilité 24 h dépasse le 90e centile de l'historique propre de la crypto
                   (fenêtre glissante de 1000 h, au moins 200 h, centile calculé AVANT la bougie) ;
- `historique`   : entrée seulement si les signaux PASSÉS de la même stratégie sur la même crypto (non chevauchants,
                   terminés avant t, frais déduits) ont une moyenne positive sur au moins 20 signaux ;
- `trois_piliers`: les trois à la fois.

Le filtre « actualités » (aucune entrée dans les 24 h suivant une actualité négative sur la crypto) est évalué par
le laboratoire seulement : le moteur ne lit pas les actualités (isolation des services).

Un filtre n'est appliqué à la simulation que si le laboratoire l'a VALIDÉ sur données inédites ET si le
propriétaire l'active ; il n'est jamais appliqué au mode réel.
"""
from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

from ..features import indicators as ind
from ..strategies.base import Signals, Strategy

FILTRES = ("technique", "statistique", "historique", "trois_piliers", "regime_favorable", "tendance_longue")
LIBELLES = {"technique": "Pilier technique (pas d'achat en tendance baissière alignée)",
            "statistique": "Pilier statistique (pas d'achat en volatilité extrême)",
            "historique": "Pilier historique (stratégie gagnante par le passé sur cette crypto)",
            "trois_piliers": "Trois piliers réunis",
            "regime_favorable": "Régime favorable (la stratégie gagnait par le passé dans le régime actuel de la crypto)",
            "tendance_longue": "Tendance longue confirmée (horizon ≈ 4 h et journalier)",
            "actualites": "Actualités négatives (aucun achat dans les 24 h)"}
MIN_SIGNAUX = 20


def masque_technique(df: pd.DataFrame) -> np.ndarray:
    c = df["close"].to_numpy(float)
    e50, e200 = ind.ema(c, 50), ind.ema(c, 200)
    baisse = (c < e50) & (e50 < e200)
    return ~np.nan_to_num(baisse, nan=0).astype(bool)


def masque_statistique(df: pd.DataFrame, q: float = 0.9) -> np.ndarray:
    c = df["close"].to_numpy(float)
    rv = pd.Series(ind.realized_vol(c, 24))
    seuil = rv.shift(1).rolling(1000, min_periods=200).quantile(q)
    ok = (rv <= seuil).to_numpy()
    return np.where(seuil.isna().to_numpy(), True, ok)  # pas assez d'historique : le filtre ne retire rien


def masque_historique(df: pd.DataFrame, entry: np.ndarray, horizon: int, rt_cost: float,
                      min_n: int = MIN_SIGNAUX) -> np.ndarray:
    """Pour chaque bougie t : moyenne des issues nettes des signaux passés TERMINÉS avant t (sortie à la clôture
    i+1+horizon <= t). Strictement causal."""
    o = df["open"].to_numpy(float)
    c = df["close"].to_numpy(float)
    n = len(c)
    ends: list[tuple[int, float]] = []
    nxt = 0
    for i in np.flatnonzero(entry):
        if i < nxt or i + 1 + horizon >= n:
            continue
        ends.append((int(i) + 1 + horizon, float(c[i + 1 + horizon] / o[i + 1] - 1 - rt_cost)))
        nxt = int(i) + horizon + 1
    ok = np.zeros(n, dtype=bool)
    s = 0.0
    k = 0
    j = 0
    for t in range(n):
        while j < len(ends) and ends[j][0] <= t:
            s += ends[j][1]
            k += 1
            j += 1
        ok[t] = k >= min_n and s / k > 0
    return ok


def masque_regime(df: pd.DataFrame, entry: np.ndarray, horizon: int, rt_cost: float, min_n: int = 10) -> np.ndarray:
    """Hypothèse issue du retour d'expérience (pertes « hypothèse invalidée ») : une stratégie n'est autorisée que
    si ses signaux PASSÉS sur cette crypto, pris dans le MÊME régime de marché (hausse, baisse, stagnation…) que la
    bougie courante et terminés avant elle, ont une issue nette moyenne positive (au moins `min_n`). Causal."""
    from ..models.regime import classify_regime

    reg = np.asarray(classify_regime(df)).astype(str)
    o = df["open"].to_numpy(float)
    c = df["close"].to_numpy(float)
    n = len(c)
    ends: list[tuple[int, str, float]] = []
    nxt = 0
    for i in np.flatnonzero(entry):
        if i < nxt or i + 1 + horizon >= n:
            continue
        ends.append((int(i) + 1 + horizon, reg[i], float(c[i + 1 + horizon] / o[i + 1] - 1 - rt_cost)))
        nxt = int(i) + horizon + 1
    ok = np.zeros(n, dtype=bool)
    acc: dict[str, list[float]] = {}
    j = 0
    for t in range(n):
        while j < len(ends) and ends[j][0] <= t:
            acc.setdefault(ends[j][1], []).append(ends[j][2])
            j += 1
        xs = acc.get(reg[t], [])
        ok[t] = len(xs) >= min_n and sum(xs) / len(xs) > 0
    return ok


def masque_tendance_longue(df: pd.DataFrame) -> np.ndarray:
    """Plusieurs horizons : pente positive d'une moyenne ≈ 4 h (EMA 200 h) ET d'une moyenne ≈ journalière (EMA 600 h),
    sur les bougies horaires passées uniquement."""
    c = df["close"].to_numpy(float)
    e200, e600 = pd.Series(ind.ema(c, 200)), pd.Series(ind.ema(c, 600))
    ok = (e200.diff(24) > 0) & (e600.diff(72) > 0) & (pd.Series(c) > e600)
    return np.nan_to_num(ok.to_numpy(), nan=0).astype(bool)


def masque(nom: str, df: pd.DataFrame, entry: np.ndarray, horizon: int, rt_cost: float) -> np.ndarray:
    if nom == "technique":
        return masque_technique(df)
    if nom == "statistique":
        return masque_statistique(df)
    if nom == "historique":
        return masque_historique(df, entry, horizon, rt_cost)
    if nom == "trois_piliers":
        return masque_technique(df) & masque_statistique(df) & masque_historique(df, entry, horizon, rt_cost)
    if nom == "regime_favorable":
        return masque_regime(df, entry, horizon, rt_cost)
    if nom == "tendance_longue":
        return masque_tendance_longue(df)
    raise ValueError(f"filtre inconnu : {nom}")


class AvecFiltre(Strategy):
    """Stratégie enveloppée d'un filtre candidat (laboratoire). Sorties et durée maximale inchangées."""

    def __init__(self, inner: Strategy, filtre: str, rt_cost: float) -> None:
        super().__init__(dict(getattr(inner, "p", {}) or {}))
        self.inner, self.filtre, self.rt_cost = inner, filtre, rt_cost
        self.name = f"{inner.name}+{filtre}"

    def signals(self, df: pd.DataFrame) -> Signals:
        s = self.inner.signals(df)
        ok = masque(self.filtre, df, s.entry, min(24, s.max_bars), self.rt_cost)
        return Signals(s.entry & ok, s.exit, s.strength, s.max_bars)


def refus(filtres: list[str] | set[str], df: pd.DataFrame, entry: np.ndarray, horizon: int,
          rt_cost: float) -> list[str]:
    """Filtres actifs qui REFUSENT une entrée à la dernière bougie (moteur, simulation seulement)."""
    out: list[str] = []
    for f in sorted(set(filtres) & set(FILTRES)):
        try:
            if not bool(masque(f, df, entry, horizon, rt_cost)[-1]):
                out.append(f)
        except Exception:  # noqa: BLE001 — filtre incalculable : prudence, l'entrée est refusée
            out.append(f)
    return out


def describe() -> list[dict[str, Any]]:
    return [{"nom": k, "libelle": LIBELLES[k]} for k in (*FILTRES, "actualites")]

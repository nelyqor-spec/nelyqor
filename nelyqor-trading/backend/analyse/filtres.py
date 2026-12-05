"""Filtres CANDIDATS dérivés des trois piliers. Ils ne peuvent que RETIRER des entrées (jamais en ajouter, jamais
modifier une sortie ni un stop) et sont tous CAUSAUX : la décision à la bougie t n'utilise que les bougies <= t.

Seuils FIXÉS À L'AVANCE (aucune optimisation sur les données du laboratoire) :
- `technique`    : pas d'entrée en tendance baissière alignée (clôture < moyenne 50 h < moyenne 200 h) ;
- `statistique`  : pas d'entrée quand la volatilité 24 h dépasse le 90e centile de l'historique propre de la crypto
                   (fenêtre glissante de 1000 h, au moins 200 h, centile calculé AVANT la bougie) ;
- `historique`   : entrée seulement si les CYCLES COMPLETS passés de la même stratégie sur la même crypto (mêmes
                   règles d'entrée, de protection et de sortie que le moteur, terminés avant t, coûts déduits) ont une
                   moyenne positive sur au moins 20 cycles (PATCH 15 : plus de sortie fictive à horizon fixe) ;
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
from ..strategies.cycle import Regles, simuler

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


def _cycles_termines(df: pd.DataFrame, sig: Signals, regles: Regles) -> list[dict[str, Any]]:
    """PATCH 15 (contre-expertise) : issues des CYCLES COMPLETS passés (mêmes règles que le moteur), triées par bougie
    de sortie. Une issue n'est connue qu'à partir de sa bougie de sortie : strictement causal."""
    return sorted(simuler(df, sig, regles), key=lambda x: x["sortie"])


def masque_historique(df: pd.DataFrame, sig: Signals, regles: Regles, min_n: int = MIN_SIGNAUX) -> np.ndarray:
    """Pour chaque bougie t : moyenne des issues nettes des cycles complets passés TERMINÉS au plus tard en t."""
    ends = _cycles_termines(df, sig, regles)
    n = len(df)
    ok = np.zeros(n, dtype=bool)
    s, k, j = 0.0, 0, 0
    for t in range(n):
        while j < len(ends) and ends[j]["sortie"] <= t:
            s += ends[j]["net"]
            k += 1
            j += 1
        ok[t] = k >= min_n and s / k > 0
    return ok


def masque_regime(df: pd.DataFrame, sig: Signals, regles: Regles, min_n: int = 10) -> np.ndarray:
    """Une stratégie n'est autorisée que si ses cycles complets PASSÉS sur cette crypto, pris dans le MÊME régime de
    marché que la bougie courante et terminés avant elle, ont une issue nette moyenne positive (au moins `min_n`)."""
    from ..models.regime import classify_regime

    reg = np.asarray(classify_regime(df)).astype(str)
    ends = _cycles_termines(df, sig, regles)
    n = len(df)
    ok = np.zeros(n, dtype=bool)
    acc: dict[str, list[float]] = {}
    j = 0
    for t in range(n):
        while j < len(ends) and ends[j]["sortie"] <= t:
            acc.setdefault(reg[ends[j]["signal"]], []).append(ends[j]["net"])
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


def masque(nom: str, df: pd.DataFrame, sig: Signals, regles: Regles) -> np.ndarray:
    if nom == "technique":
        return masque_technique(df)
    if nom == "statistique":
        return masque_statistique(df)
    if nom == "historique":
        return masque_historique(df, sig, regles)
    if nom == "trois_piliers":
        return masque_technique(df) & masque_statistique(df) & masque_historique(df, sig, regles)
    if nom == "regime_favorable":
        return masque_regime(df, sig, regles)
    if nom == "tendance_longue":
        return masque_tendance_longue(df)
    raise ValueError(f"filtre inconnu : {nom}")


class AvecFiltre(Strategy):
    """Stratégie enveloppée d'un filtre candidat (laboratoire). Sorties et durée maximale inchangées."""

    def __init__(self, inner: Strategy, filtre: str, regles: Regles | None = None) -> None:
        super().__init__(dict(getattr(inner, "p", {}) or {}))
        self.inner, self.filtre, self.regles = inner, filtre, regles or Regles()
        self.name = f"{inner.name}+{filtre}"

    def signals(self, df: pd.DataFrame) -> Signals:
        s = self.inner.signals(df)
        ok = masque(self.filtre, df, s, self.regles)
        return Signals(s.entry & ok, s.exit, s.strength, s.max_bars)


def refus(filtres: list[str] | set[str], df: pd.DataFrame, sig: Signals, regles: Regles) -> list[str]:
    """Filtres actifs qui REFUSENT une entrée à la dernière bougie (moteur, simulation seulement)."""
    out: list[str] = []
    for f in sorted(set(filtres) & set(FILTRES)):
        try:
            if not bool(masque(f, df, sig, regles)[-1]):
                out.append(f)
        except Exception:  # noqa: BLE001 — filtre incalculable : prudence, l'entrée est refusée
            out.append(f)
    return out


def describe() -> list[dict[str, Any]]:
    return [{"nom": k, "libelle": LIBELLES[k]} for k in (*FILTRES, "actualites")]

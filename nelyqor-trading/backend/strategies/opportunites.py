"""PATCH 23 (détection active des opportunités) — stratégies de LABORATOIRE complétant celles du moteur.

Audit (avant ajout) — déjà présentes et ACTIVES dans le moteur (`base.py`) :
- suivi de tendance  → `trend_following` (EMA 21/50/200 alignées, pente positive) ;
- accélération / momentum → `momentum` ;
- cassure de résistance → `breakout` (canal de 48 bougies + volume) ;
- retour à la moyenne → `mean_reversion` (z-score, ADX faible) ;
- achat d'un repli en tendance → `swing` (RSI de repli dans une tendance montante) ;
- rebond après chute → `rebound` (chute ≥ 12 % puis stabilisation).
Au laboratoire (`pro.py`, désactivées, toutes négatives après frais au PATCH 20) : break_retest, liquidity_sweep,
vwap_pullback, opening_range, volume_profile, mean_reversion_pro, momentum_squeeze, paires.

MANQUANTS, ajoutés ici (DÉSACTIVÉS par défaut ; jamais activés automatiquement) :
- `retournement`   : RETOURNEMENT de tendance baissière → haussière ;
- `creux_reprise`  : ACHAT D'UN CREUX seulement après une REPRISE CONFIRMÉE (distingue la vraie reprise du simple
                     rebond technique sans suite, « dead-cat bounce »).

Chaque stratégie définit sa propre ENTRÉE, sa SORTIE (invalidation) et un STOP STRUCTUREL connu à la clôture du
signal. Aucune donnée future : chaque valeur à l'indice t n'utilise que les bougies ≤ t ; l'exécution a lieu au plus
tôt à l'ouverture de t + 1. Paramètres PRÉ-ENREGISTRÉS (fixés avant toute mesure, non optimisés sur les résultats).
"""
from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

from ..features import indicators as ind
from .base import Strategy
from .pro import SignauxPro

ACTIVES_PAR_DEFAUT = False


def _bool(x: np.ndarray) -> np.ndarray:
    return np.nan_to_num(np.asarray(x, dtype=float), nan=0.0).astype(bool)


def _roll(x: np.ndarray, n: int, f: str) -> np.ndarray:
    s = pd.Series(x).rolling(n, min_periods=n)
    return (s.max() if f == "max" else s.min() if f == "min" else s.sum()).to_numpy()


class _Labo(Strategy):
    DEFAUTS: dict[str, Any] = {}

    def __init__(self, params: dict[str, Any] | None = None) -> None:
        super().__init__({**self.DEFAUTS, **(params or {})})


class Retournement(_Labo):
    """Retournement de tendance : une baisse ÉTABLIE (moyenne lente orientée à la baisse, prix sous elle) puis
    - un PLUS BAS PLUS HAUT (le dernier creux ne casse pas le creux de la baisse),
    - la cassure du dernier sommet de réaction (structure de marché redevenue haussière),
    - le prix repasse au-dessus de sa moyenne intermédiaire, sur un volume supérieur à la normale.
    Invalidation : clôture sous le plus bas plus haut (structure cassée). Stop structurel : sous ce creux."""

    name = "retournement"
    DEFAUTS = {"lent": 100, "inter": 21, "baisse": 72, "pivot": 12, "vol_rel": 1.2, "max_bars": 96}

    def signals(self, df: pd.DataFrame) -> SignauxPro:
        h, lo, c, v = (df[k].to_numpy(dtype=float) for k in ("high", "low", "close", "volume"))
        p = self.p
        lent, inter = ind.ema(c, int(p["lent"])), ind.ema(c, int(p["inter"]))
        nb, k = int(p["baisse"]), int(p["pivot"])
        # baisse établie, mesurée AVANT la fenêtre de retournement (k bougies)
        pente = pd.Series(lent).diff(nb // 2).shift(k).to_numpy()
        sous = pd.Series(c < lent).shift(k).rolling(nb, min_periods=nb).mean().to_numpy()
        baisse_etablie = (pente < 0) & (sous >= 0.7)
        creux_baisse = pd.Series(lo).shift(k).rolling(nb, min_periods=nb).min().to_numpy()   # creux de la baisse
        creux_recent = _roll(lo, k, "min")                                                    # dernier creux
        plus_bas_plus_haut = creux_recent > creux_baisse
        sommet_reaction = pd.Series(h).shift(1).rolling(k, min_periods=k).max().to_numpy()
        cassure = c > sommet_reaction
        vol = ind.rel_volume(v, 48) >= float(p["vol_rel"])
        cond = baisse_etablie & plus_bas_plus_haut & cassure & (c > inter) & vol
        prev = np.roll(cond, 1)
        prev[0] = False
        entree = _bool(cond) & ~_bool(prev)
        sortie = c < creux_recent * 0.999
        force = np.clip(np.nan_to_num((c - creux_recent) / np.maximum(c, 1e-12)) * 10, 0, 1)
        return SignauxPro(entree, _bool(sortie), force, int(p["max_bars"]), creux_recent * 0.995)


class CreuxReprise(_Labo):
    """Achat d'un creux APRÈS une reprise confirmée — jamais pendant la chute.

    1. Chute significative : le prix a perdu au moins `chute_atr` ATR depuis le plus haut de la fenêtre ;
    2. Ralentissement de la baisse : le plus bas n'a pas été enfoncé depuis `stabilise` bougies et les rendements
       récents sont supérieurs à ceux de la phase de chute (la pression vendeuse s'épuise) ;
    3. Pression acheteuse : part du volume échangé sur bougies haussières ≥ `part_achat` sur les dernières bougies ;
    4. Filtre anti-rebond sans suite (« dead-cat bounce ») : la reprise doit regagner au moins `retracement` de la
       chute ET clôturer au-dessus du plus haut de la bougie du creux ; un rebond faible, à faible volume, est rejeté.
    Invalidation : clôture sous le creux. Stop structurel : sous le creux (0,5 %)."""

    name = "creux_reprise"
    DEFAUTS = {"fenetre": 72, "chute_atr": 5.0, "stabilise": 4, "part_achat": 0.55, "retracement": 0.382,
               "max_bars": 72}

    def signals(self, df: pd.DataFrame) -> SignauxPro:
        o, h, lo, c, v = (df[k].to_numpy(dtype=float) for k in ("open", "high", "low", "close", "volume"))
        p = self.p
        n, k = int(p["fenetre"]), int(p["stabilise"])
        a = ind.atr(h, lo, c)
        sommet = _roll(h, n, "max")
        creux = _roll(lo, n, "min")
        chute = (sommet - creux) / np.where(a > 0, a, np.nan)
        # le creux de la fenêtre est plus ancien que `stabilise` bougies (non enfoncé depuis)
        creux_recents = _roll(lo, k, "min")
        stabilise = creux_recents > creux
        # ralentissement : rendement moyen des k dernières bougies > rendement moyen des k précédentes
        r = np.concatenate([[np.nan], np.diff(np.log(np.maximum(c, 1e-12)))])
        rk = pd.Series(r).rolling(k, min_periods=k).mean().to_numpy()
        ralentit = rk > pd.Series(rk).shift(k).to_numpy()
        # pression acheteuse (volume sur bougies haussières), connue à la clôture
        haussier = np.where(c > o, v, 0.0)
        part = _roll(haussier, 2 * k, "sum") / np.maximum(_roll(v, 2 * k, "sum"), 1e-12)
        # anti-faux rebond : retracement suffisant de la chute + clôture au-dessus du plus haut de la bougie du creux
        retr = (c - creux) / np.maximum(sommet - creux, 1e-12)
        idx_creux = pd.Series(lo).rolling(n, min_periods=n).apply(np.argmin, raw=True).to_numpy()
        haut_creux = np.full(len(c), np.nan)
        ok = ~np.isnan(idx_creux)
        pos = np.flatnonzero(ok)
        haut_creux[pos] = h[(pos - (n - 1) + idx_creux[pos].astype(int))]
        cond = ((chute >= float(p["chute_atr"])) & stabilise & ralentit & (part >= float(p["part_achat"]))
                & (retr >= float(p["retracement"])) & (c > haut_creux))
        prev = np.roll(cond, 1)
        prev[0] = False
        entree = _bool(cond) & ~_bool(prev)
        sortie = c < creux * 1.0
        force = np.clip(np.nan_to_num(part) - 0.4, 0, 1)
        return SignauxPro(entree, _bool(sortie), force, int(p["max_bars"]), creux * 0.995)


STRATEGIES_OPPORTUNITES: dict[str, type[_Labo]] = {c.name: c for c in (Retournement, CreuxReprise)}

# Pour chaque stratégie : les conditions de marché où elle est appropriée (achat au comptant seulement).
DESCRIPTIONS: dict[str, dict[str, str]] = {
    "retournement": {"libelle": "Retournement de tendance", "entree": "plus bas plus haut + cassure du sommet de "
                     "réaction + reprise de la moyenne 21, volume > normale, après une baisse établie",
                     "sortie": "clôture sous le dernier creux (structure cassée)", "stop": "sous le dernier creux"},
    "creux_reprise": {"libelle": "Achat du creux après reprise confirmée", "entree": "chute ≥ 5 ATR, creux non "
                      "enfoncé depuis 4 bougies, baisse qui ralentit, volume acheteur ≥ 55 %, reprise ≥ 38,2 % de la "
                      "chute et au-dessus du plus haut de la bougie du creux", "sortie": "clôture sous le creux",
                      "stop": "sous le creux"},
}

__all__ = ["ACTIVES_PAR_DEFAUT", "DESCRIPTIONS", "STRATEGIES_OPPORTUNITES", "CreuxReprise", "Retournement"]

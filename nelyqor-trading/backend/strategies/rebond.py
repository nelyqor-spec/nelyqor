"""PATCH 26 — LABORATOIRE : variantes de la stratégie Rebound (aucune n'est activée dans le moteur).

La stratégie d'origine (`base.Rebound`, gelée) achète après une chute ≥ 12 % sur 24 h suivie d'une stabilisation de
3 bougies (plus bas récent au-dessus du plus bas antérieur et clôture supérieure à celle d'il y a 3 bougies).
Les variantes ci-dessous AJOUTENT des confirmations à ce même signal ; elles ne le remplacent pas. Toutes sont
CAUSALES : la décision à la clôture de la bougie i n'utilise que les bougies ≤ i (vérifié par les tests).

Familles de confirmation (définies AVANT l'évaluation sur les périodes inédites ; voir PRE_ENREGISTREMENT) :
- fin de baisse : la vente ralentit (variation des 6 dernières bougies supérieure à celle des 6 précédentes) et la
  clôture repasse au-dessus de sa moyenne exponentielle courte (première confirmation de hausse) ;
- pression acheteuse (données de bougies uniquement, aucune donnée de carnet inventée) : position moyenne de la
  clôture dans l'amplitude des bougies de stabilisation et volume relatif (la part du volume haussier est calculée
  et publiée mais n'a montré aucun pouvoir discriminant en développement) ;
- capitulation : pic de volume pendant la chute (≥ 5,5 × le volume moyen des 3 jours précédents) ;
- confirmation non tardive : la clôture est entre 0,75 et 3 ATR au-dessus du plus bas récent (rebond amorcé, achat
  pas encore tardif) ;
- contexte 4 h (calculé sur les bougies horaires, sans bougie 4 h incomplète) : les 4 dernières heures sont
  haussières et leur plus bas est supérieur à celui des 4 heures précédentes.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import numpy as np
import pandas as pd

from ..features.indicators import atr
from .base import Signals, Strategy, _clip01

PARAMS_ORIGINE: dict[str, Any] = {"drop_lookback": 24, "min_drop": 0.12, "stabilize_bars": 3, "max_bars": 48}


def _roll_max(x: np.ndarray, n: int, shift: int = 0) -> np.ndarray:
    return pd.Series(x).shift(shift).rolling(n, min_periods=n).max().to_numpy()


def _roll_min(x: np.ndarray, n: int, shift: int = 0) -> np.ndarray:
    return pd.Series(x).shift(shift).rolling(n, min_periods=n).min().to_numpy()


def _roll_mean(x: np.ndarray, n: int, shift: int = 0) -> np.ndarray:
    return pd.Series(x).shift(shift).rolling(n, min_periods=n).mean().to_numpy()


def caracteristiques(df: pd.DataFrame, p: dict[str, Any] | None = None, echelle: int = 1) -> dict[str, np.ndarray]:
    """Caractéristiques causales du rebond. `echelle` = nombre de bougies par heure (1 en 1h, 4 en 15m)."""
    p = {**PARAMS_ORIGINE, **(p or {})}
    o, h, lo, c, v = (df[k].to_numpy(dtype=float) for k in ("open", "high", "low", "close", "volume"))
    n, k = int(p["drop_lookback"]) * echelle, int(p["stabilize_bars"]) * echelle
    # --- signal d'origine (formule identique à base.Rebound) ---
    peak = _roll_max(h, n, k)
    drop = 1 - c / peak
    recent_low = _roll_min(lo, k)
    prior_low = _roll_min(lo, n, k)
    stabilise = (recent_low >= prior_low) & (c > pd.Series(c).shift(k).to_numpy())
    origine = (drop > float(p["min_drop"])) & stabilise
    a = atr(h, lo, c)
    # --- fin de baisse ---
    w = 6 * echelle
    roc_recent = c / pd.Series(c).shift(w).to_numpy() - 1
    roc_avant = pd.Series(c).shift(w).to_numpy() / pd.Series(c).shift(2 * w).to_numpy() - 1
    ema = pd.Series(c).ewm(span=8 * echelle, adjust=False).mean().to_numpy()
    deceleration = roc_recent > roc_avant
    au_dessus_ema = c > ema
    # --- pression acheteuse (bougies) ---
    amp = np.where(h > lo, h - lo, np.nan)
    clv = (c - lo) / amp
    clv_k = _roll_mean(np.nan_to_num(clv, nan=0.5), k)
    haussier = (c > o).astype(float)
    vol_k = pd.Series(v).rolling(k, min_periods=k).sum().to_numpy()
    vol_up_k = pd.Series(v * haussier).rolling(k, min_periods=k).sum().to_numpy()
    part_up = np.clip(np.where(vol_k > 0, vol_up_k / np.where(vol_k > 0, vol_k, 1.0), 0.5), 0.0, 1.0)  # sommes glissantes : arrondis
    vol_moy = _roll_mean(v, 72 * echelle, k)
    vrel = np.where(vol_moy > 0, _roll_mean(v, k) / np.where(vol_moy > 0, vol_moy, 1.0), np.nan)
    # --- capitulation : pic de volume dans la fenêtre de chute ---
    vol_ref = _roll_mean(v, 72 * echelle, n + k)
    pic = _roll_max(v, n, k)
    capitulation = np.where(vol_ref > 0, pic / np.where(vol_ref > 0, vol_ref, 1.0), 0.0)
    # --- anti-achat tardif ---
    extension = np.where(a > 0, (c - recent_low) / np.where(a > 0, a, 1.0), np.inf)
    # --- contexte 4 h, à partir des 4 dernières heures COMPLÈTES ---
    q = 4 * echelle
    c_q = pd.Series(c).shift(q).to_numpy()
    low_q = _roll_min(lo, q)
    low_q_avant = _roll_min(lo, q, q)
    contexte_4h = (c > c_q) & (low_q > low_q_avant)
    return {"origine": np.nan_to_num(origine).astype(bool), "drop": np.nan_to_num(drop), "atr": a,
            "recent_low": recent_low, "deceleration": np.nan_to_num(deceleration).astype(bool),
            "au_dessus_ema": au_dessus_ema, "clv": clv_k, "part_up": part_up, "vrel": vrel,
            "capitulation": capitulation, "extension": extension,
            "contexte_4h": np.nan_to_num(contexte_4h).astype(bool)}


@dataclass(frozen=True)
class Variante:
    code: str
    description: str
    fin_de_baisse: bool = False      # clôture au-dessus de la moyenne exponentielle courte (première confirmation)
    deceleration: bool = False       # la vente ralentit (variation 6 bougies > variation des 6 précédentes)
    pression: bool = False           # volume relatif et position de clôture
    capitulation: bool = False       # pic de volume pendant la chute
    confirmation: bool = False       # rebond déjà amorcé (≥ extension_min ATR) sans être tardif (≤ extension_max ATR)
    contexte_4h: bool = False
    clv_min: float = 0.5
    vrel_min: float = 0.8
    capitulation_min: float = 5.5
    extension_min: float = 0.75
    extension_max: float = 3.0
    min_drop: float = 0.12
    echelle: int = 1                 # 1 = signal horaire ; 4 = signal sur bougies de 15 min (détection plus précoce)


# PRÉ-ENREGISTREMENT (figé avant toute évaluation sur les périodes inédites ; ne jamais modifier a posteriori).
# Les seuils (0,5 ; 0,8 ; 5,5 ; 0,75 ; 3,0) sont les bornes des tiers observés sur la période de DÉVELOPPEMENT
# (données déjà vues aux patchs 20 à 25, 614 signaux d'origine) ; ils ne sont jamais réajustés sur les données inédites.
VARIANTES: dict[str, Variante] = {v.code: v for v in (
    Variante("R0", "Rebound d'origine"),
    Variante("R0_8", "Rebound d'origine, chute minimale 8 %", min_drop=0.08),
    Variante("R0_16", "Rebound d'origine, chute minimale 16 %", min_drop=0.16),
    Variante("RA", "fin de baisse : clôture au-dessus de la moyenne courte + décélération de la vente",
             fin_de_baisse=True, deceleration=True),
    Variante("RB", "pression acheteuse : volume relatif ≥ 0,8 et clôtures dans la moitié haute", pression=True),
    Variante("RC", "capitulation : pic de volume ≥ 5,5 × la moyenne pendant la chute", capitulation=True),
    Variante("RD", "contexte 4 h haussier (4 dernières heures en hausse, plus bas relevé)", contexte_4h=True),
    Variante("RT", "rebond confirmé mais non tardif (0,75 à 3 ATR au-dessus du plus bas)", confirmation=True),
    Variante("RE", "fin de baisse + pression + capitulation", fin_de_baisse=True, pression=True, capitulation=True),
    Variante("RF", "chute profonde (16 %) + fin de baisse", fin_de_baisse=True, min_drop=0.16),
    Variante("R15", "Rebound détecté sur bougies de 15 min (plus précoce), confirmé non tardif", confirmation=True,
             echelle=4),
)}


class ReboundVariante(Strategy):
    """Rebound d'origine + confirmations de la variante. Sortie et durée identiques à l'origine."""

    def __init__(self, variante: Variante, params: dict[str, Any] | None = None) -> None:
        super().__init__({**PARAMS_ORIGINE, **(params or {}), "min_drop": variante.min_drop})
        self.v = variante
        self.name = f"rebound_{variante.code.lower()}"

    def signals(self, df: pd.DataFrame) -> Signals:
        v, e = self.v, int(self.v.echelle)
        f = caracteristiques(df, self.p, echelle=e)
        ok = f["origine"].copy()
        if v.fin_de_baisse:
            ok &= f["au_dessus_ema"]
        if v.deceleration:
            ok &= f["deceleration"]
        if v.pression:
            ok &= (np.nan_to_num(f["clv"]) >= v.clv_min) & (np.nan_to_num(f["vrel"]) >= v.vrel_min)
        if v.capitulation:
            ok &= f["capitulation"] >= v.capitulation_min
        if v.confirmation:
            ok &= (f["extension"] >= v.extension_min) & (f["extension"] <= v.extension_max)
        if v.contexte_4h:
            ok &= f["contexte_4h"]
        c = df["close"].to_numpy(dtype=float)
        exit_ = c < f["recent_low"] * 0.99
        return Signals(np.nan_to_num(ok).astype(bool), np.nan_to_num(exit_).astype(bool),
                       _clip01(f["drop"] * 3), int(self.p["max_bars"]) * e)


def ecart_abdi_ranaldo(df: pd.DataFrame) -> float:
    """Écart achat-vente relatif estimé à partir des seuls prix haut/bas/clôture (Abdi & Ranaldo, 2017).
    Sert à NE PAS sous-estimer les coûts sur les marchés moins liquides : coût retenu = max(hypothèse, estimation)."""
    c = np.log(df["close"].to_numpy(dtype=float))
    eta = (np.log(df["high"].to_numpy(dtype=float)) + np.log(df["low"].to_numpy(dtype=float))) / 2
    if len(c) < 50:
        return 0.0
    s2 = 4 * np.nanmean((c[:-1] - eta[:-1]) * (c[:-1] - eta[1:]))
    return float(np.sqrt(max(0.0, s2)))

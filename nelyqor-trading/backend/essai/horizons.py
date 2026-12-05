"""PATCH 16 — les 21 horizons d'analyse, agrégés de façon CAUSALE.

Règles (TRANSMISSION_PATCH_16, section horizons) :
- horizons : 1, 5, 10, 15, 20, 30, 40, 50 min ; 1 h à 12 h (pas d'une heure) ; 24 h ;
- agrégation par seaux UTC alignés sur l'époque (``ts // H * H``) ; un seau n'est utilisable que s'il est
  CLÔTURÉ (fin ≤ instant de décision) ET entièrement REÇU (réception de chaque bougie source ≤ instant de décision) ;
- un seau incomplet (bougie source manquante) est un TROU EXPLICITE : aucune interpolation, aucun report du dernier
  prix ; ses valeurs sont NaN et ``complet`` vaut False ;
- un horizon qui n'est pas un multiple entier de la cadence source est INDISPONIBLE (jamais approché) ;
- horizon de sélection, cadence de surveillance et durée de détention sont trois paramètres distincts
  (``ParametresHorizon``) ; aucun vote à l'unanimité, aucun ordre par horizon.
Ce module ne lit que les données qu'on lui donne : il n'importe ni le moteur principal ni le réseau."""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

MINUTE_MS = 60_000
HORIZONS_MIN: tuple[int, ...] = (1, 5, 10, 15, 20, 30, 40, 50, *(60 * h for h in range(1, 13)), 1440)
assert len(HORIZONS_MIN) == 21


def libelle(h_min: int) -> str:
    return f"{h_min} min" if h_min < 60 else (f"{h_min // 60} h")


@dataclass(frozen=True)
class ParametresHorizon:
    """Trois notions séparées : l'horizon qui SÉLECTIONNE, la cadence à laquelle la position est SURVEILLÉE, et la
    durée de DÉTENTION visée (maximale). Aucune n'est déduite des autres."""
    selection_min: int
    surveillance_min: int
    detention_max_min: int

    def __post_init__(self) -> None:
        if self.selection_min not in HORIZONS_MIN:
            raise ValueError(f"horizon de sélection hors des 21 horizons : {self.selection_min}")
        if self.surveillance_min <= 0 or self.detention_max_min <= 0:
            raise ValueError("cadence de surveillance et détention strictement positives")


def disponible(h_min: int, cadence_source_min: int) -> bool:
    return h_min >= cadence_source_min and h_min % cadence_source_min == 0


def agreger(source: pd.DataFrame, h_min: int, cadence_source_min: int, t_decision_ms: int) -> pd.DataFrame:
    """Agrège ``source`` (index ``ts`` en ms = OUVERTURE de la bougie ; colonnes open, high, low, close, volume,
    recu_ms) en seaux de ``h_min`` minutes, en n'utilisant QUE ce qui était connu à ``t_decision_ms``.

    Retour : index = ouverture du seau ; colonnes open, high, low, close, volume, n, complet. Les seaux entre le
    premier et le dernier seau clôturé figurent tous (trous explicites, NaN)."""
    if not disponible(h_min, cadence_source_min):
        raise ValueError(f"horizon {h_min} min indisponible depuis une cadence de {cadence_source_min} min")
    H = h_min * MINUTE_MS
    b = cadence_source_min * MINUTE_MS
    attendu = h_min // cadence_source_min
    vide = pd.DataFrame(columns=["open", "high", "low", "close", "volume", "n", "complet"])
    if source.empty:
        return vide
    s = source[(source.index.to_numpy() + b <= t_decision_ms) & (source["recu_ms"].to_numpy() <= t_decision_ms)]
    if s.empty:
        return vide
    s = s[~s.index.duplicated(keep=False)]  # doublons contradictoires : rejetés tous les deux (jamais choisis)
    seau = (s.index.to_numpy() // H) * H
    g = s.assign(_ts=s.index.to_numpy()).groupby(seau, sort=True)
    out = pd.DataFrame({"open": g["open"].first(), "high": g["high"].max(), "low": g["low"].min(),
                        "close": g["close"].last(), "volume": g["volume"].sum(), "n": g["close"].count()})
    out = out[out.index.to_numpy() + H <= t_decision_ms]  # seau clôturé
    if out.empty:
        return vide
    out["complet"] = out["n"] == attendu
    # contrôle d'ordre interne : la première/dernière bougie du seau doivent être aux bornes, sinon trou
    premiers, derniers = g["_ts"].min(), g["_ts"].max()
    out["complet"] &= (premiers.reindex(out.index).to_numpy() == out.index.to_numpy())
    out["complet"] &= (derniers.reindex(out.index).to_numpy() == out.index.to_numpy() + H - b)
    complet = out["complet"].to_numpy(dtype=bool)
    out.loc[~complet, ["open", "high", "low", "close", "volume"]] = np.nan
    plein = pd.Index(np.arange(int(out.index.min()), int(out.index.max()) + H, H), name="ts")
    out = out.reindex(plein)
    out["n"] = out["n"].fillna(0).astype(int)
    out["complet"] = out["complet"].astype("boolean").fillna(False).astype(bool)
    return out


def rendement_log(agg: pd.DataFrame, k: int = 1) -> float | None:
    """Rendement logarithmique des ``k`` DERNIERS seaux clôturés ; None si l'un d'eux est un trou."""
    if len(agg) < k + 1:
        return None
    fen = agg.iloc[-(k + 1):]
    if not bool(fen["complet"].all()):
        return None
    a, z = float(fen["close"].iloc[0]), float(fen["close"].iloc[-1])
    if not (a > 0 and z > 0):
        return None
    return float(np.log(z / a))


def tableau_horizons(source: pd.DataFrame, cadence_source_min: int, t_decision_ms: int,
                     horizons: tuple[int, ...] = HORIZONS_MIN) -> dict[int, dict[str, float | bool | None]]:
    """État des 21 horizons à l'instant de décision : rendement du dernier seau, disponibilité, trou."""
    out: dict[int, dict[str, float | bool | None]] = {}
    for h in horizons:
        if not disponible(h, cadence_source_min):
            out[h] = {"disponible": False, "rendement": None, "trou": None}
            continue
        agg = agreger(source, h, cadence_source_min, t_decision_ms)
        r = rendement_log(agg, 1)
        out[h] = {"disponible": True, "rendement": r,
                  "trou": bool(len(agg) and not agg["complet"].iloc[-1])}
    return out

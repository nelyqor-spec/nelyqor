"""PATCH 27 — reconnaissance de la structure du marché (OBSERVATION seulement).

Décrit la situation de la DERNIÈRE bougie clôturée : tendance (1 h et 4 h), range, consolidation, repli dans une
tendance, cassure, impulsion, retournement, faux signal, essoufflement, rebond, supports et résistances proches.
Aucune donnée future (chaque mesure n'utilise que les bougies jusqu'à la dernière incluse). Le résultat est enregistré
avec les signaux et publié ; il ne déclenche AUCUN achat et ne modifie aucune stratégie : son utilité financière n'est
pas démontrée (au laboratoire, la meilleure reconnaissance de structure classait mieux mais perdait de l'argent).
"""
from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

MIN_BARRES = 60


def _pente(x: np.ndarray, n: int) -> float:
    """Pente normalisée (par barre, en fraction du prix) d'une régression sur les n dernières valeurs."""
    y = np.log(x[-n:])
    t = np.arange(len(y), dtype=float)
    t -= t.mean()
    return float((t * (y - y.mean())).sum() / (t * t).sum())


def _tendance(close: np.ndarray, sigma: float) -> str:
    if len(close) < 48 or sigma <= 0:
        return "indéterminée"
    court, long_ = _pente(close, 12), _pente(close, 48)
    seuil = 0.15 * sigma
    if long_ > seuil and court > -seuil:
        return "haussière"
    if long_ < -seuil and court < seuil:
        return "baissière"
    return "sans tendance"


def _4h(df: pd.DataFrame) -> pd.DataFrame:
    """Bougies 4 h CLÔTURÉES seulement, construites à partir des bougies 1 h (le groupe en cours est écarté)."""
    idx = pd.to_datetime(df.index.astype("int64"), unit="ms", utc=True)
    d = df.set_axis(idx)
    g = d.resample("4h", label="left", closed="left")
    r = pd.DataFrame({"high": g["high"].max(), "low": g["low"].min(), "close": g["close"].last(),
                      "n": g["close"].count()}).dropna()
    r = r[r["n"] == 4]
    if len(r) and idx[-1] < r.index[-1] + pd.Timedelta(hours=3):
        r = r.iloc[:-1]
    return r


def reconnaitre(df: pd.DataFrame | None) -> dict[str, Any] | None:
    """Description de la structure à la dernière bougie 1 h clôturée, ou None si l'historique est insuffisant."""
    if df is None or len(df) < MIN_BARRES:
        return None
    d = df.tail(400)
    c = d["close"].to_numpy(float)
    h = d["high"].to_numpy(float)
    lo = d["low"].to_numpy(float)
    v = d["volume"].to_numpy(float) if "volume" in d else np.ones(len(d))
    if not np.isfinite(c).all() or (c <= 0).any():
        return None
    r = np.diff(np.log(c))
    sigma = float(np.std(r[-168:])) if len(r) >= 24 else 0.0
    if sigma <= 0:
        return None
    t1 = _tendance(c, sigma)
    d4 = _4h(d)
    t4 = _tendance(d4["close"].to_numpy(float), sigma * 2) if len(d4) >= 48 else "indéterminée"

    haut20, bas20 = float(h[-21:-1].max()), float(lo[-21:-1].min())
    largeur20 = (haut20 - bas20) / c[-1]
    largeur_hist = pd.Series(h).rolling(20).max().sub(pd.Series(lo).rolling(20).min()).div(pd.Series(c)).dropna()
    rang_largeur = float((largeur_hist < largeur20).mean()) if len(largeur_hist) > 20 else 0.5
    vrel = float(v[-1] / np.median(v[-49:-1])) if np.median(v[-49:-1]) > 0 else 1.0
    z = float(r[-1] / sigma)
    evenements: list[str] = []
    if c[-1] > haut20:
        evenements.append("cassure haussière" + (" avec volume" if vrel >= 1.5 else " sans volume"))
    if c[-1] < bas20:
        evenements.append("cassure baissière")
    if abs(z) >= 2.5:
        evenements.append("impulsion haussière" if z > 0 else "impulsion baissière")
    # faux signal : une cassure dans les 3 bougies précédentes, invalidée par la clôture actuelle
    for k in (2, 3, 4):
        if len(c) > 24 + k and c[-k] > float(h[-20 - k:-k].max()) and c[-1] < float(h[-20 - k:-k].max()):
            evenements.append("fausse cassure (retour sous le niveau cassé)")
            break
    if t1 == "haussière" and _pente(c, 6) < 0 and c[-1] > bas20:
        evenements.append("repli dans une tendance haussière")
    if t1 == "haussière" and c[-1] >= haut20 * 0.995 and _pente(c, 6) < _pente(c, 24) * 0.3:
        evenements.append("essoufflement (hausse qui ralentit près des plus hauts)")
    if (c[-25:-1].max() / c[-25:-1].min() - 1) > 6 * sigma * np.sqrt(24) / 2 and _pente(c, 24) < 0 < _pente(c, 4):
        evenements.append("rebond après une chute")
    if t4 == "baissière" and t1 == "haussière":
        evenements.append("retournement possible (1 h haussière contre 4 h baissière)")
    if t4 == "haussière" and t1 == "baissière":
        evenements.append("retournement possible (1 h baissière contre 4 h haussière)")

    if t1 == "sans tendance":
        situation = "consolidation (range étroit)" if rang_largeur < 0.25 else "range"
    else:
        situation = f"tendance {t1}"
    supports = sorted({round(float(x), 10) for x in (bas20, float(lo[-49:-1].min()))})
    resistances = sorted({round(float(x), 10) for x in (haut20, float(h[-49:-1].max()))})
    return {
        "situation": situation, "tendance_1h": t1, "tendance_4h": t4,
        "alignement": t1 == t4 and t1 in ("haussière", "baissière"),
        "evenements": evenements, "volatilite_horaire": round(sigma, 6), "rang_largeur_range": round(rang_largeur, 3),
        "volume_relatif": round(vrel, 3), "rendement_z": round(z, 3),
        "supports": supports, "resistances": resistances,
        "statut": "observation : utilité financière non démontrée, n'autorise aucun achat",
    }

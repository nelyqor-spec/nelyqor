"""PATCH 15 — évaluation d'une stratégie sur son CYCLE COMPLET : entrée → gestion → sortie → résultat net.

Corrige le défaut statistique de l'ancien moteur, qui estimait l'espérance d'une entrée avec une détention FIXE de
24 bougies alors que les sorties réellement exécutées sont différentes (stop, invalidation, durée maximale).
Le moteur (estimation avant achat) et le laboratoire utilisent CETTE fonction, avec les MÊMES règles opérationnelles :

- signal connu à la clôture de la bougie i ; achat à l'OUVERTURE de i + latence (jamais au prix déjà vu) ;
- stop fixé à l'entrée : clôture du signal − `stop_atr` × ATR (règle du moteur) ; touché -> sortie à
  min(stop, ouverture) (gap traversant), glissement et demi-écart déduits ; stop ET signal de sortie dans la même
  bougie : le stop est supposé (prudent) ;
- invalidation : signal de sortie de la stratégie à la clôture, après `min_hold` bougies -> sortie à l'ouverture suivante ;
- durée maximale de la stratégie -> sortie à l'ouverture suivante ;
- frais taker à l'achat et à la vente, demi-écart et glissement à chaque ordre ;
- RENOUVELLEMENT : après une position, un nouvel achat exige que le signal d'entrée soit d'abord redevenu FAUX puis
  VRAI (configuration renouvelée) — la persistance du signal qui a déclenché l'achat précédent ne suffit jamais. Aucun
  délai arbitraire : un nouveau signal indépendant peut être pris immédiatement.
Les résultats sont des rendements NETS sur le montant engagé (frais d'achat compris).
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from statistics import NormalDist
from typing import Any

import numpy as np
import pandas as pd

from ..features.indicators import atr
from .base import Signals


@dataclass(frozen=True)
class Regles:
    frais: float = 0.0025          # taker Bitvavo, par ordre
    demi_ecart: float = 0.0005     # moitié de l'écart achat/vente, par ordre (remplacé par l'écart réel en direct)
    glissement: float = 0.0010     # par ordre (10 points de base, comme la simulation du moteur)
    latence: int = 1               # bougies entre le signal et l'exécution
    stop_atr: float = 2.5
    min_hold: int = 3
    renouvellement: bool = True

    def degradees(self) -> Regles:
        """Conditions d'exécution DÉGRADÉES (robustesse) : frais ×1,6, écart ×3, glissement ×3, latence +1."""
        return Regles(self.frais * 1.6, self.demi_ecart * 3, self.glissement * 3, self.latence + 1, self.stop_atr,
                      self.min_hold, self.renouvellement)


def simuler(df: pd.DataFrame, sig: Signals, r: Regles, debut: int = 0, fin: int | None = None,
            atr_v: np.ndarray | None = None) -> list[dict[str, Any]]:
    """Positions TERMINÉES dont le signal tombe dans [debut, fin). Une seule position à la fois par stratégie."""
    o, h, lo = (df[k].to_numpy(dtype=float) for k in ("open", "high", "low"))
    c = df["close"].to_numpy(dtype=float)
    n = len(c) if fin is None else min(fin, len(c))
    a = atr(h, lo, c) if atr_v is None else atr_v
    out: list[dict[str, Any]] = []
    cout_ordre = r.demi_ecart + r.glissement
    arme, i = True, max(0, debut)
    while i < n:
        if not sig.entry[i]:
            arme = True
            i += 1
            continue
        if not arme or not (a[i] == a[i] and a[i] > 0):
            i += 1
            continue
        e = i + r.latence
        if e >= len(c):
            break
        px_e = o[e] * (1 + cout_ordre)
        stop = c[i] - r.stop_atr * a[i]
        sortie, raison, j = None, None, e
        while j < len(c):
            if lo[j] <= stop:
                sortie, raison = min(stop, o[j]) * (1 - cout_ordre), "stop"
                break
            tenue = j - e + 1
            if j + 1 < len(c) and ((tenue >= r.min_hold and sig.exit[j]) or tenue >= sig.max_bars):
                raison = "invalidation" if (tenue >= r.min_hold and sig.exit[j]) else "durée maximale"
                j += 1
                sortie = o[j] * (1 - cout_ordre)
                break
            j += 1
        if sortie is None:                                   # position encore ouverte en fin de données : non comptée
            break
        net = sortie * (1 - r.frais) / (px_e * (1 + r.frais)) - 1
        out.append({"signal": i, "entree": e, "sortie": j, "net": float(net), "raison": raison, "barres": j - e,
                    "brut": float(sortie / px_e - 1)})
        # renouvellement : le signal doit être redevenu FAUX au moins une fois depuis le signal précédent
        arme = (not r.renouvellement) or bool((~sig.entry[i + 1:min(j, n - 1) + 1]).any())
        i = j
    return out


def estimer(nets: list[float] | np.ndarray, k: float = 2.0) -> dict[str, Any]:
    """Espérance nette par position, incertitude (erreur type), statistique t et borne basse prudente."""
    x = np.asarray(nets, dtype=float)
    n = len(x)
    if n == 0:
        return {"n": 0, "moyenne": None, "ecart_type": None, "erreur_type": None, "t": None, "borne_basse": None}
    m = float(x.mean())
    sd = float(x.std(ddof=1)) if n > 1 else float("nan")
    se = sd / math.sqrt(n) if n > 1 else float("inf")
    return {"n": n, "moyenne": m, "ecart_type": sd, "erreur_type": se, "t": m / se if se and se == se and se > 0 else None,
            "borne_basse": m - k * se if n > 1 else None,
            "quantiles": {q: float(np.quantile(x, q / 100)) for q in (10, 25, 50, 75, 90)}}


def seuil_tests_multiples(m: int, alpha: float = 0.10) -> float:
    """Seuil t unilatéral corrigé de Bonferroni pour m hypothèses examinées dans le même cycle de décision : avec
    6 stratégies × 40 marchés, une règle sans aucun avantage franchirait un seuil fixe t >= 1 environ une fois sur six."""
    return NormalDist().inv_cdf(1 - alpha / max(1, m))


def horizon(barres: float | None, ms_barre: int) -> str | None:
    """Horizon d'investissement déduit de la durée médiane RÉELLE des cycles simulés (jamais inventé)."""
    if barres is None:
        return None
    h = barres * ms_barre / 3_600_000
    return "court terme" if h < 6 else "moyen terme" if h < 72 else "long terme"

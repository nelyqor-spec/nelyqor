"""PATCH 23 (détection active) — SIMULATION MONTE-CARLO de l'onglet Analyse (INFORMATIVE UNIQUEMENT).

Ce calcul n'intervient dans AUCUNE décision du moteur : il est servi par l'API, en arrière-plan, à la demande, et
n'est jamais lu par le moteur de décision. Il n'a pas été démontré qu'il prévoit quoi que ce soit : il le restera
tant que des tests indépendants (`scripts/etude_montecarlo.py`, calibration hors échantillon) ne l'ont pas montré.

Méthode : 2 000 trajectoires à partir des 60 derniers jours de bougies 15 min RÉELLES CLÔTURÉES du marché.
Rééchantillonnage par BLOCS STATIONNAIRE (Politis & Romano, 1994) : des blocs consécutifs de bougies (longueur
aléatoire géométrique, moyenne 24 bougies = 6 h) sont recollés. Contrairement au tirage indépendant de rendements, il
CONSERVE la dépendance temporelle courte (enchaînements, retours partiels) et les GRAPPES DE VOLATILITÉ à l'intérieur
d'un bloc. Variante « régime » : les débuts de blocs ne sont tirés que dans les périodes dont la volatilité réalisée
(24 h) est du même tiers que la volatilité actuelle (conserve le régime de volatilité présent).
Chaque bougie tirée apporte ses trois mouvements relatifs (clôture, plus haut, plus bas par rapport à la clôture
précédente) : un objectif ou un stop atteint en cours de bougie est détecté, pas seulement aux clôtures.

Pour chaque horizon (15 min, 1 h, 4 h, 24 h, 7 j) : part des trajectoires où l'OBJECTIF est touché en premier (vert),
où le STOP est touché en premier (rouge), où ni l'un ni l'autre n'est touché (bleu). Si les deux sont touchés dans la
même bougie, l'ordre est inconnu : la trajectoire est comptée « rouge » (hypothèse prudente) et ce cas est compté.
Objectif et stop dépendent de la stratégie (multiples d'ATR, tableau PRÉ-ENREGISTRÉ ci-dessous) ; l'objectif est net
des frais, le stop est au niveau de prix du moteur.
"""
from __future__ import annotations

import math
import time
from typing import Any

import numpy as np

PAS_MS = 900_000
JOURS = 60
TRAJECTOIRES = 2000
BLOC_MOYEN = 24
HORIZONS = {"15 min": 1, "1 h": 4, "4 h": 16, "24 h": 96, "7 j": 672}
FRAIS_ALLER_RETOUR = 2 * (0.0025 + 0.0005 + 0.001)       # frais preneur + demi-écart + glissement, par ordre
# objectif / stop en multiples d'ATR horaire (14), par stratégie — PRÉ-ENREGISTRÉ (règle du moteur : stop 2,5 ATR,
# objectif 2 R pour les stratégies de tendance ; 1,5 R pour les stratégies de retour / rebond)
PROFILS: dict[str, tuple[float, float]] = {
    "momentum": (5.0, 2.5), "breakout": (5.0, 2.5), "trend_following": (5.0, 2.5), "retournement": (5.0, 2.5),
    "mean_reversion": (3.75, 2.5), "swing": (3.75, 2.5), "rebound": (3.75, 2.5), "creux_reprise": (3.75, 2.5),
    "defaut": (5.0, 2.5),
}
LIMITES = [
    "Le passé ne se répète pas : les trajectoires recollent des morceaux des 60 derniers jours ; un événement absent "
    "de cette période (annonce, piratage, radiation, krach) ne peut pas apparaître.",
    "Les blocs conservent la dépendance et la volatilité sur quelques heures seulement ; au-delà (24 h, 7 j), les "
    "tendances longues et les changements de régime sont mal représentés.",
    "60 jours = environ 5 760 bougies : les queues de distribution (mouvements extrêmes) sont sous-représentées.",
    "Quand l'objectif et le stop sont touchés dans la même bougie de 15 min, l'ordre réel est inconnu : la trajectoire "
    "est comptée au stop (prudent).",
    "Aucune calibration démontrée : ces pourcentages ne sont PAS des probabilités fiables et ne déclenchent aucun "
    "achat ni aucune vente.",
]


def mouvements(bougies: list[list[float]]) -> np.ndarray:
    """(n−1, 3) : log(clôture/clôture précédente), log(plus haut/clôture précédente), log(plus bas/clôture précédente)."""
    a = np.asarray(bougies, dtype=float)
    c_prec = a[:-1, 4]
    ok = (c_prec > 0) & (a[1:, 2] > 0) & (a[1:, 3] > 0) & (a[1:, 4] > 0)
    m = np.stack([np.log(a[1:, 4] / c_prec), np.log(a[1:, 2] / c_prec), np.log(a[1:, 3] / c_prec)], axis=1)
    return m[ok]


def atr_relatif(bougies: list[list[float]], n: int = 14) -> float:
    """ATR horaire (14) relatif au dernier prix, à partir des bougies 15 min regroupées par 4."""
    a = np.asarray(bougies, dtype=float)
    k = len(a) // 4
    if k < n + 1:
        return float("nan")
    g = a[len(a) - 4 * k:]
    h = g[:, 2].reshape(k, 4).max(axis=1)
    lo = g[:, 3].reshape(k, 4).min(axis=1)
    c = g[:, 4].reshape(k, 4)[:, -1]
    tr = np.maximum(h[1:] - lo[1:], np.maximum(abs(h[1:] - c[:-1]), abs(lo[1:] - c[:-1])))
    return float(tr[-n:].mean() / c[-1])


def indices_blocs(n: int, longueur: int, trajectoires: int, rng: np.random.Generator,
                  debuts_admis: np.ndarray | None = None) -> np.ndarray:
    """Indices (trajectoires, longueur) du rééchantillonnage par blocs stationnaire, circulaire."""
    p = 1.0 / BLOC_MOYEN
    nouveau = rng.random((trajectoires, longueur)) < p
    nouveau[:, 0] = True
    if debuts_admis is not None and len(debuts_admis) >= BLOC_MOYEN:
        tirage = debuts_admis[rng.integers(0, len(debuts_admis), (trajectoires, longueur))]
    else:
        tirage = rng.integers(0, n, (trajectoires, longueur))
    idx = np.empty((trajectoires, longueur), dtype=np.int64)
    idx[:, 0] = tirage[:, 0]
    for t in range(1, longueur):
        idx[:, t] = np.where(nouveau[:, t], tirage[:, t], (idx[:, t - 1] + 1) % n)
    return idx


def debuts_meme_regime(m: np.ndarray, fenetre: int = 96) -> np.ndarray | None:
    """Indices dont la volatilité réalisée (24 h) est dans le même tiers que la volatilité actuelle."""
    if len(m) < 3 * fenetre:
        return None
    r2 = np.convolve(m[:, 0] ** 2, np.ones(fenetre), "valid")       # vol réalisée se terminant à chaque indice
    q1, q2 = np.quantile(r2, [1 / 3, 2 / 3])
    actuel = r2[-1]
    tiers = 0 if actuel <= q1 else (1 if actuel <= q2 else 2)
    classe = np.digitize(r2, [q1, q2])
    return np.flatnonzero(classe == tiers) + fenetre - 1


def simuler(bougies: list[list[float]], strategie: str = "defaut", trajectoires: int = TRAJECTOIRES,
            methode: str = "blocs", graine: int | None = None, echantillon: int = 40,
            objectif_stop: tuple[float, float] | None = None) -> dict[str, Any]:
    """Monte-Carlo sur bougies 15 min CLÔTURÉES `[[ts, o, h, l, c, v], …]` (ordre chronologique)."""
    t0 = time.perf_counter()
    if len(bougies) < 4 * BLOC_MOYEN * 4:
        return {"disponible": False, "raison": "historique insuffisant (moins de 4 jours de bougies 15 min)"}
    m = mouvements(bougies)
    atr = atr_relatif(bougies)
    if not math.isfinite(atr) or atr <= 0:
        return {"disponible": False, "raison": "ATR indisponible"}
    k_obj, k_stop = objectif_stop or PROFILS.get(strategie, PROFILS["defaut"])
    # objectif NET des frais (le prix doit monter de k_obj ATR + coûts pour un gain net de k_obj ATR) ; stop au
    # niveau de prix du moteur (k_stop ATR sous l'entrée), la perte nette y est donc k_stop ATR + coûts
    obj = math.log(1 + k_obj * atr + FRAIS_ALLER_RETOUR)
    stop = math.log(max(1e-6, 1 - k_stop * atr))
    longueur = max(HORIZONS.values())
    rng = np.random.default_rng(graine)
    debuts = debuts_meme_regime(m) if methode == "regime" else None
    idx = indices_blocs(len(m), longueur, trajectoires, rng, debuts) if methode != "iid" else \
        rng.integers(0, len(m), (trajectoires, longueur))
    x = m[idx]                                            # (T, L, 3)
    cum = np.cumsum(x[:, :, 0], axis=1)
    prec = np.concatenate([np.zeros((trajectoires, 1)), cum[:, :-1]], axis=1)
    haut = prec + x[:, :, 1]
    bas = prec + x[:, :, 2]
    touche_obj = haut >= obj
    touche_stop = bas <= stop
    jamais = longueur + 1
    t_obj = np.where(touche_obj.any(axis=1), touche_obj.argmax(axis=1), jamais)
    t_stop = np.where(touche_stop.any(axis=1), touche_stop.argmax(axis=1), jamais)
    out_h: dict[str, Any] = {}
    for nom, n in HORIZONS.items():
        dans_obj, dans_stop = t_obj < n, t_stop < n
        vert = dans_obj & (~dans_stop | (t_obj < t_stop))
        rouge = dans_stop & (~dans_obj | (t_stop <= t_obj))
        ambigu = dans_obj & dans_stop & (t_obj == t_stop)
        fin = np.exp(cum[:, n - 1]) - 1
        out_h[nom] = {"barres": n, "vert": float(vert.mean()), "rouge": float(rouge.mean()),
                      "bleu": float(1 - vert.mean() - rouge.mean()), "ambigus": int(ambigu.sum()),
                      "variation_quantiles": {str(q): float(np.quantile(fin, q / 100)) for q in (5, 25, 50, 75, 95)}}
    # échantillon de trajectoires (affichage), colorées selon l'issue à 24 h
    n24 = HORIZONS["24 h"]
    choix = rng.choice(trajectoires, size=min(echantillon, trajectoires), replace=False)
    pas_aff = 2
    traces = []
    for i in choix:
        issue = ("vert" if t_obj[i] < n24 and t_obj[i] < t_stop[i] else
                 "rouge" if t_stop[i] < n24 else "bleu")
        traces.append({"issue": issue, "points": [round(float(math.exp(v) - 1), 5) for v in cum[i, :n24:pas_aff]]})
    return {"disponible": True, "methode": {"blocs": "blocs stationnaires (moyenne 6 h)", "regime":
                                            "blocs stationnaires, même tiers de volatilité",
                                            "iid": "tirage indépendant (référence)"}[methode],
            "trajectoires": trajectoires, "bougies": len(bougies), "pas_ms": PAS_MS,
            "strategie": strategie, "atr_horaire_relatif": atr,
            "objectif_relatif": float(math.exp(obj) - 1), "stop_relatif": float(math.exp(stop) - 1),
            "objectif_atr": k_obj, "stop_atr": k_stop, "frais_aller_retour": FRAIS_ALLER_RETOUR,
            "horizons": out_h, "traces": traces, "traces_pas_ms": PAS_MS * pas_aff,
            "limites": LIMITES, "informatif": True,
            "calcul_ms": round((time.perf_counter() - t0) * 1000, 1)}


__all__ = ["HORIZONS", "LIMITES", "PROFILS", "TRAJECTOIRES", "atr_relatif", "debuts_meme_regime", "indices_blocs",
           "mouvements", "simuler"]

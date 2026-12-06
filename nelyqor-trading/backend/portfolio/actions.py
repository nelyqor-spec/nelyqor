"""Comparateur systématique d'actions : acheter au marché, ordre limité, attendre, conserver, vendre totalement,
vendre partiellement, réallouer. Chaque action reçoit une espérance NETTE (frais, spread, glissement inclus),
une incertitude (erreur-type) et une borne basse prudente ; l'action retenue doit battre « rester en euros »
(espérance 0, coût d'opportunité) d'une marge d'incertitude.

Les espérances sont estimées sur les CYCLES COMPLETS passés de la même règle (`cycle.simuler` : mêmes entrées,
protections et sorties que le moteur), y compris pour l'ordre limité : seuls les remplissages réellement possibles
(traversée stricte du prix) sont comptés — ce qui mesure la sélection adverse (un limité se remplit surtout quand le
prix baisse). Aucune probabilité de succès n'est inventée ni affichée."""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Any

import numpy as np
import pandas as pd

from ..strategies.base import Signals
from ..strategies.cycle import Regles


@dataclass
class ActionEstimate:
    action: str
    esperance: float  # rendement net moyen attendu (fraction), 0 = rester en euros
    erreur_type: float
    n: int
    details: dict[str, Any] = field(default_factory=dict)

    @property
    def borne_basse(self) -> float:
        return self.esperance - 2 * self.erreur_type


def _stats(x: np.ndarray) -> tuple[float, float, int]:
    if len(x) < 2:
        return 0.0, float("inf"), int(len(x))
    return float(np.mean(x)), float(np.std(x, ddof=1) / np.sqrt(len(x))), int(len(x))


def compare_entry(df: pd.DataFrame, sig: Signals, regles: Regles, fin: int | None = None,
                  atr_v: np.ndarray | None = None) -> list[ActionEstimate]:
    """PATCH 15 (contre-expertise) : actions d'entrée comparées sur le CYCLE COMPLET (`cycle.simuler`), avec les
    règles de sortie réellement appliquées (stop ATR, invalidation, durée maximale, renouvellement) — plus aucune
    sortie fictive à horizon fixe. Le limité est estimé PAR SIGNAL : taux de remplissage × espérance des cycles remplis
    (non rempli = rester en euros), ce qui mesure la sélection adverse ; attendre = latence d'une bougie de plus."""
    from ..strategies.cycle import simuler

    fin = len(df) - 1 if fin is None else fin
    m = [p["net"] for p in simuler(df, sig, replace(regles, ordre="marche"), fin=fin, atr_v=atr_v)]
    cpt: dict[str, int] = {}
    lim = [p["net"] for p in simuler(df, sig, replace(regles, ordre="limite"), fin=fin, atr_v=atr_v, compteurs=cpt)]
    w = [p["net"] for p in simuler(df, sig, replace(regles, ordre="marche", latence=regles.latence + 1), fin=fin,
                                   atr_v=atr_v)]
    mm, se_m, n_m = _stats(np.asarray(m))
    ml, se_l, n_l = _stats(np.asarray(lim))
    mw, se_w, n_w = _stats(np.asarray(w))
    p_fill = (len(lim) / cpt["signaux"]) if cpt.get("signaux") else 0.0
    return [
        ActionEstimate("attendre_en_euros", 0.0, 0.0, 0, {"cout_opportunite": "référence : 0 % (euros)"}),
        ActionEstimate("acheter_marche", mm, se_m, n_m, {"methode": "cycle complet"}),
        ActionEstimate("acheter_limite", p_fill * ml, se_l * p_fill, n_l,
                       {"taux_remplissage": p_fill, "esperance_si_rempli": ml, "methode": "cycle complet"}),
        ActionEstimate("attendre_1_bougie", mw, se_w, n_w, {"methode": "cycle complet"}),
    ]


def compare_exit(gross_hold: np.ndarray, sell_cost: float, partial_fraction: float = 0.5,
                 min_order_ok_partial: bool = True) -> list[ActionEstimate]:
    """`gross_hold` : rendements futurs historiques d'une position dans la même situation (ex. après un
    signal d'invalidation). Conserver = espérance de ces rendements ; vendre = -coût de sortie évité plus tard
    (la vente est inévitable : on compare donc « vendre maintenant » à « vendre plus tard »)."""
    h, se, n = _stats(gross_hold)
    out = [ActionEstimate("conserver", h, se, n), ActionEstimate("vendre_totalement", 0.0, 0.0, 0)]
    if min_order_ok_partial:
        out.append(ActionEstimate("vendre_partiellement", partial_fraction * h, partial_fraction * se, n,
                                  {"fraction_conservee": partial_fraction}))
    return out


def realloc_gain(held_edge: ActionEstimate, cand_edge: ActionEstimate, switch_cost: float, hysteresis: float = 0.002
                 ) -> ActionEstimate:
    """Réallouer seulement si l'avantage du candidat dépasse celui de la position + coûts de changement +
    hystérésis, avec marge d'incertitude (évite la rotation inutile)."""
    diff = cand_edge.esperance - held_edge.esperance - switch_cost - hysteresis
    se = float(np.hypot(cand_edge.erreur_type, held_edge.erreur_type))
    return ActionEstimate("reallouer", diff, se, min(cand_edge.n, held_edge.n),
                          {"cout_changement": switch_cost, "hysteresis": hysteresis})


def best_action(cands: list[ActionEstimate], k: float = 2.0) -> ActionEstimate:
    """Action à la meilleure borne basse (espérance − k × erreur type) ; « attendre en euros » / « conserver » si rien
    ne la dépasse. PATCH 4 : `k` vient du profil (avant : 2 fixe, quel que soit le profil). k = 2 : inchangé."""
    def low(c: ActionEstimate) -> float:
        return c.esperance - k * c.erreur_type if k != 2.0 else c.borne_basse
    safe = [c for c in cands if np.isfinite(low(c))]
    return max(safe, key=low)


def pick_reallocation(held: dict[str, ActionEstimate], candidate: ActionEstimate, switch_cost: float,
                      hysteresis: float = 0.002) -> tuple[str | None, ActionEstimate | None]:
    """Position à libérer au profit du candidat (la plus faible), seulement si la borne basse du gain est > 0."""
    if not held:
        return None, None
    weakest = min(held, key=lambda k: held[k].esperance)
    g = realloc_gain(held[weakest], candidate, switch_cost, hysteresis)
    return (weakest, g) if g.borne_basse > 0 else (None, g)

"""PATCH 29 — EXPLORATION CONTRÔLÉE de la simulation (DÉSACTIVÉE par défaut ; activable par le propriétaire seulement).

But : mesurer EN CONDITIONS RÉELLES de marché, avec de très petites positions FICTIVES, les signaux qu'une stratégie
active émet et que la garde principale refuse UNIQUEMENT parce que le seuil statistique n'est pas atteint
(espérance nette passée POSITIVE sur au moins 20 cycles complets, mais t sous le seuil corrigé des tests multiples).

Règles (fixées par le propriétaire avant toute mesure, non ajustées sur les résultats) :
- SIMULATION seulement, jamais en réel ; activée et arrêtée par le propriétaire (arrêt toujours possible) ;
- motif unique accepté : « seuil statistique non atteint ». Ne sont JAMAIS contournés : historique insuffisant
  (moins de 20 cycles), espérance nette négative ou nulle démontrée, renouvellement du signal, signal obsolète,
  filtres validés, position déjà ouverte, écart achat/vente excessif, stop invalide, données périmées, erreurs
  techniques, éligibilité du marché (liquidité, statut), invariants, Guardian ;
- budget : 50 € au plus engagés à la fois (et jamais plus de 10 % du capital fictif), positions expérimentales de
  toutes natures confondues ;
- montant par position : 5 à 10 € ; le minimum Bitvavo ou le minimum protégeable par un stop est retenu (le plus petit
  montant permis) ; au-delà de 10 €, la position est refusée (jamais agrandie) ;
- au plus 3 positions expérimentales ouvertes simultanément (toutes natures confondues) ;
- perte au stop (frais, écart et glissement compris) ≤ 1 % du capital fictif ;
- stop à 2,5 ATR posé à l'achat, jamais abaissé ; sorties de la stratégie inchangées ;
- marquage distinct (méthode, `details.experimental.type = "exploration"`, journal dédié) et bilan séparé.
Aucun achat n'est créé pour augmenter le nombre de transactions : sans signal d'une stratégie active, rien n'est
acheté.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_UP, Decimal
from typing import Any

from ..core.num import D

CLE_REGLAGE = "exploration_controlee_simulation"
CLE_JOURNAL = "exploration_journal_simulation"
METHODE = "exploration contrôlée (PATCH 29)"
MOTIF = "avantage net non démontré"          # motif de la garde : seuil statistique non atteint


@dataclass(frozen=True)
class ReglesExploration:
    budget_eur: Decimal = D("50")
    budget_fraction_max: Decimal = D("0.10")
    montant_min_eur: Decimal = D("5")
    montant_max_eur: Decimal = D("10")
    positions_max: int = 3
    ecart_max: float = 0.004
    perte_max_fraction: Decimal = D("0.01")
    n_min: int = 20


REGLES = ReglesExploration()


@dataclass
class ContexteExploration:
    """Transmis par le moteur à `DecisionEngine.evaluate_entry` quand l'exploration est ACTIVE (simulation)."""

    engage: Decimal       # euros engagés dans TOUTES les positions expérimentales ouvertes
    positions: int        # positions expérimentales ouvertes (toutes natures)


def budget(equity: Decimal) -> Decimal:
    return min(REGLES.budget_eur, equity * REGLES.budget_fraction_max)


def montant(minimum: Decimal, equity: Decimal, ctx: ContexteExploration, disponible: Decimal,
            frais: Decimal, perte_frac_stop: float) -> tuple[Decimal, str | None]:
    """Plus petit montant permis (5 € au moins), borné à 10 €, au budget restant, à la trésorerie et à la perte au stop.
    Renvoie (montant, motif du refus ou None)."""
    r = REGLES
    if ctx.positions >= r.positions_max:
        return D(0), f"exploration : déjà {ctx.positions} positions expérimentales ouvertes (maximum {r.positions_max})"
    m = max(minimum, r.montant_min_eur).quantize(D("0.01"), rounding=ROUND_UP)
    if m > r.montant_max_eur:
        return D(0), (f"exploration : montant minimal {m:.2f} € (minimum Bitvavo ou protégeable par le stop) supérieur "
                      f"au plafond de {r.montant_max_eur:.0f} € par position")
    reste = budget(equity) - ctx.engage
    if m > reste:
        return D(0), f"exploration : budget insuffisant ({ctx.engage:.2f} € engagés sur {budget(equity):.2f} €)"
    if m * (1 + frais) > disponible:
        return D(0), "exploration : trésorerie fictive insuffisante"
    if m * D(str(perte_frac_stop)) > equity * r.perte_max_fraction:
        return D(0), "exploration : perte au stop supérieure à 1 % du capital fictif"
    return m, None


def invariants(d: dict[str, Any]) -> str | None:
    """Invariants d'une proposition d'exploration, revérifiés juste avant la soumission."""
    e = d.get("experimental") or {}
    if e.get("type") != "exploration":
        return "proposition d'exploration sans trace"
    if int(e.get("n_cycles") or 0) < REGLES.n_min:
        return "historique insuffisant : l'exploration ne le contourne pas"
    if float(e.get("esperance_nette") or 0) <= 0:
        return "espérance nette non positive : l'exploration ne la contourne pas"
    m = d.get("montant_eur")
    if m is None or not REGLES.montant_min_eur <= D(str(m)) <= REGLES.montant_max_eur:
        return f"montant {m} € hors de la plage 5 à 10 €"
    stop, ref = d.get("stop"), d.get("prix_reference_achat")
    if stop is None or ref is None or not 0 < float(stop) < float(ref):
        return "stop non situé sous le prix d'entrée"
    pe, bp = d.get("perte_estimee_au_stop_eur"), d.get("budget_perte_eur")
    if pe is None or bp is None or float(pe) > float(bp) + 1e-9:
        return f"perte au stop {pe} € > budget {bp} €"
    return None


def resume_regles() -> dict[str, Any]:
    r = REGLES
    return {"budget_eur": str(r.budget_eur), "budget_fraction_max": str(r.budget_fraction_max),
            "montant_min_eur": str(r.montant_min_eur), "montant_max_eur": str(r.montant_max_eur),
            "positions_max": r.positions_max, "ecart_max": r.ecart_max,
            "perte_max_fraction": str(r.perte_max_fraction), "n_min_cycles": r.n_min,
            "motif_unique": "seuil statistique non atteint (espérance positive, t sous le seuil corrigé)"}

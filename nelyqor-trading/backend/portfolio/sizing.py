"""Dimensionnement : applique simultanément toutes les contraintes. Peut renvoyer 0 ; ne force jamais un minimum."""
from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal

from ..core.config import HardLimits
from ..core.num import ZERO, D
from ..market_data.models import MarketInfo
from .risk import position_cap


@dataclass
class SizingResult:
    amount_quote: Decimal
    reasons: list[str] = field(default_factory=list)
    binding: str = ""


def size_buy(*, equity: Decimal, available_quote: Decimal, current_exposure: Decimal, position_value: Decimal,
             risk: float, confidence: float, limits: HardLimits, market: MarketInfo, fee_rate: Decimal,
             depth_quote: Decimal, stress_loss_frac: Decimal, max_stress_loss_eur: Decimal,
             optimizer_target: Decimal | None = None, reserve_fraction: Decimal | None = None,
             cap_base_fraction: Decimal = D("0.5"), exposure_fraction: Decimal | None = None,
             round_up_to_min: bool = False, min_protegeable: Decimal | None = None,
             budget_arrondi: Decimal | None = None) -> SizingResult:
    """`reserve_fraction` et `exposure_fraction` (profil) ne peuvent que DURCIR les bornes immuables.

    PATCH 6 — `min_protegeable` : montant d'achat minimal pour que la quantité reçue puisse être PROTÉGÉE par un stop
    valide chez Bitvavo (quantité × déclencheur ≥ minimum de l'ordre, après glissement et arrondi de la quantité) et
    revendue. Le minimum effectif est le plus grand du minimum d'achat et de ce minimum protégeable : un achat
    « acceptable à l'achat » mais impossible à protéger n'est plus jamais passé.

    PATCH 19 (P0) — l'arrondi au minimum respecte AUSSI le budget de risque : le plafond de risque (score, règle des
    45/100, confiance) et, s'il est fourni, `budget_arrondi` (½ Kelly plein et objectif J > 0, decision.py). Avant, seuls
    les plafonds « durs » étaient vérifiés : un montant réduit par le risque pouvait être presque doublé."""
    reasons: list[str] = []
    reserve = equity * max(limits.min_reserve_fraction, reserve_fraction or ZERO)
    expo = min(limits.max_total_exposure_fraction, exposure_fraction) if exposure_fraction is not None \
        else limits.max_total_exposure_fraction
    caps: dict[str, Decimal] = {
        "disponible_apres_reserve": available_quote - reserve,
        "plafond_risque": position_cap(equity, risk, confidence, base_fraction=cap_base_fraction) - position_value,
        "max_position": equity * limits.max_position_fraction - position_value,
        "exposition_totale": equity * expo - current_exposure,
        "max_ordre": limits.max_order_eur,
        "profondeur": depth_quote * D("0.1"),  # ne pas consommer plus de 10 % de la profondeur proche
    }
    if stress_loss_frac > 0:
        caps["perte_stress"] = max_stress_loss_eur / stress_loss_frac
    if optimizer_target is not None:
        caps["optimiseur"] = optimizer_target
    if market.max_order_quote:
        caps["max_bitvavo"] = market.max_order_quote
    binding = min(caps, key=lambda k: caps[k])
    amt = max(ZERO, caps[binding])
    # les frais sont prélevés sur le disponible : garder la marge pour la commission
    amt = min(amt, (available_quote - reserve) / (1 + fee_rate)) if available_quote > reserve else ZERO
    amt = market.round_quote(max(ZERO, amt))
    if risk > 45:
        reasons.append(f"risque {risk:.0f}/100 > 45 : montant réduit par le plafond")
    mn = market.min_order_quote
    if min_protegeable is not None and min_protegeable > mn:
        mn = min_protegeable
    if amt < mn:
        # PATCH 4 (profil qui l'autorise) : capital de 100 €, minimum Bitvavo 5 € — un montant calculé d'au moins la
        # moitié du minimum est porté AU minimum seulement si TOUS les plafonds durs (trésorerie après réserve,
        # position max, exposition, ordre max, profondeur, perte de stress, max Bitvavo) le permettent.
        hard = [v for k, v in caps.items() if k not in ("plafond_risque", "optimiseur")]
        fits = all(v >= mn for v in hard) and (available_quote - reserve) / (1 + fee_rate) >= mn
        up = _ceil_quote(market, mn)
        dans_budget = caps["plafond_risque"] >= up and (budget_arrondi is None or budget_arrondi >= up)
        if round_up_to_min and amt >= mn / 2 and fits and not dans_budget:
            budget = min(caps["plafond_risque"], budget_arrondi if budget_arrondi is not None else caps["plafond_risque"])
            reasons.append(f"minimum {up} € au-dessus du budget de risque {market.round_quote(max(ZERO, budget))} € "
                           f"(plafond de risque, ½ Kelly, objectif J > 0) : achat refusé, aucun arrondi vers le haut")
            return SizingResult(ZERO, reasons, "budget_risque")
        if round_up_to_min and amt >= mn / 2 and fits:
            quoi = "minimum Bitvavo" if mn == market.min_order_quote else "minimum protégeable (achat + stop valide)"
            reasons.append(f"montant {amt} porté au {quoi} {up} : plafonds durs, perte de stress et budget de risque "
                           f"respectés")
            return SizingResult(up, reasons, "minimum_bitvavo" if mn == market.min_order_quote else "minimum_protegeable")
        if mn > market.min_order_quote:
            lim = min(hard + [(available_quote - reserve) / (1 + fee_rate)])
            reasons.append(f"montant {amt} < minimum protégeable {_ceil_quote(market, mn)} € (achat minimum "
                           f"{market.min_order_quote} € ET stop de protection valide : quantité × stop ≥ "
                           f"{market.min_order_quote} € après glissement et arrondis) : achat refusé"
                           + ("" if lim >= mn else f" ; plafond dur le plus bas {market.round_quote(max(ZERO, lim))} €"))
            return SizingResult(ZERO, reasons, "minimum_protegeable")
        reasons.append(f"montant {amt} < minimum Bitvavo {market.min_order_quote} : refusé (pas d'arrondi vers le haut)")
        return SizingResult(ZERO, reasons, binding)
    return SizingResult(amt, reasons, binding)


def _ceil_quote(market: MarketInfo, q: Decimal) -> Decimal:
    """Arrondi VERS LE HAUT au pas de cotation (un minimum ne doit jamais être manqué par arrondi)."""
    r = market.round_quote(q)
    if r < q:
        r += D(1).scaleb(-market.notional_decimals)
    return r


def min_achat_protegeable(market: MarketInfo, prix_achat: Decimal, stop: Decimal,
                          glissement: Decimal = D("0.005"), marge: Decimal = D("0.01")) -> Decimal | None:
    """PATCH 6 — montant d'achat (euros dépensés hors frais) minimal pour que la position reçue puisse porter un stop
    VALIDE chez Bitvavo et être revendue :
    - quantité reçue (pire cas) = montant / (prix × (1 + glissement)), arrondie VERS LE BAS au pas de quantité ;
    - stop valide : quantité ≥ minimum en base ET quantité × déclencheur ≥ minimum en euros (× (1 + marge)) ;
    - les frais d'achat sont comptés à part (prélevés sur le disponible) ; s'ils étaient prélevés sur la quantité,
      la marge les couvre (0,25 % < 1 %).
    Le déclencheur ne peut ensuite que MONTER (jamais abaissé) : la validité du stop est donc acquise.
    None = pas de stop calculable (pas d'exigence supplémentaire)."""
    if stop <= 0 or prix_achat <= 0:
        return None
    pas = D(1).scaleb(-market.quantity_decimals)
    q_min = max(market.min_order_base, market.min_order_quote * (1 + marge) / stop)
    q_min = (q_min / pas).to_integral_value(rounding="ROUND_CEILING") * pas + pas  # un pas de plus : arrondi bas
    return _ceil_quote(market, q_min * prix_achat * (1 + glissement))

"""PATCH 15 — positions INDÉPENDANTES par horizon et risque au niveau du portefeuille.

Règles (préparées pour l'activation future des stratégies par horizon ; aucune n'est active aujourd'hui) :
- au plus DEUX positions par crypto, d'horizons DIFFÉRENTS (jamais deux positions du même horizon sur un marché) ;
- identité PERSISTANTE : identifiant = mode + marché + horizon + exécution d'ouverture ; jamais réattribuée ;
- Bitvavo ne connaît qu'UN solde par crypto : la quantité vendable d'une position est bornée par SA propre quantité
  ET par le solde réel diminué des quantités déjà réservées par les ventes en cours des autres positions ; une vente
  en cours sur la même position interdit toute seconde vente (pas de double ordre) ;
- migration : une position existante (antérieure au PATCH 15) reçoit l'horizon « non déterminé » — l'horizon n'est
  JAMAIS deviné après coup ;
- risque de portefeuille : uniquement les plafonds DÉJÀ fixés par le propriétaire (HardLimits) ; aucune tolérance au
  risque n'est inventée.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

HORIZONS_VALIDES = ("court terme", "moyen terme", "long terme")
NON_DETERMINE = "non déterminé (position antérieure au PATCH 15)"
MAX_PAR_CRYPTO = 2


@dataclass
class PositionH:
    id: str
    mode: str
    marche: str
    horizon: str
    quantite: Decimal
    cout_eur: Decimal
    ouverture_ms: int
    strategie: str | None = None
    vente_en_cours: Decimal = Decimal(0)        # quantité réservée par un ordre de vente non terminé
    these: dict[str, Any] = field(default_factory=dict)


def identifiant(mode: str, marche: str, horizon: str, fill_id: str) -> str:
    return f"{mode}:{marche}:{horizon}:{fill_id}"


def peut_ouvrir(positions: list[PositionH], marche: str, horizon: str) -> tuple[bool, str]:
    if horizon not in HORIZONS_VALIDES:
        return False, "horizon inconnu : refus"
    sur = [p for p in positions if p.marche == marche and p.quantite > 0]
    if any(p.horizon == horizon for p in sur):
        return False, f"une position {horizon} existe déjà sur {marche}"
    if any(p.horizon == NON_DETERMINE for p in sur):
        return False, f"position existante d'horizon non déterminé sur {marche} : aucune seconde position"
    if len(sur) >= MAX_PAR_CRYPTO:
        return False, f"déjà {len(sur)} positions sur {marche} (maximum {MAX_PAR_CRYPTO})"
    return True, "autorisé"


def quantite_vendable(positions: list[PositionH], pos_id: str, solde_echange: Decimal) -> tuple[Decimal, str]:
    p = next((x for x in positions if x.id == pos_id), None)
    if p is None:
        return Decimal(0), "position inconnue"
    if p.vente_en_cours > 0:
        return Decimal(0), "vente déjà en cours pour cette position : aucun second ordre"
    reserve_autres = sum((x.vente_en_cours for x in positions if x.marche == p.marche and x.id != p.id), Decimal(0))
    disponible = max(Decimal(0), solde_echange - reserve_autres)
    q = min(p.quantite, disponible)
    if q < p.quantite:
        return q, "solde de l'échange inférieur à la quantité de la position : vente limitée au solde réel"
    return q, "quantité de la position"


def repartir_execution(positions: list[PositionH], pos_id: str, quantite: Decimal) -> None:
    """Une vente exécutée ne réduit QUE la position qui l'a demandée (jamais une autre position du même marché)."""
    p = next(x for x in positions if x.id == pos_id)
    if quantite > p.quantite:
        raise ValueError("vente supérieure à la quantité de la position : refusée")
    part = quantite / p.quantite
    p.cout_eur -= p.cout_eur * part          # coût moyen de LA position, sans effet sur les autres
    p.quantite -= quantite
    p.vente_en_cours = max(Decimal(0), p.vente_en_cours - quantite)


def migrer(existantes: dict[str, dict[str, Any]], mode: str) -> list[PositionH]:
    """Positions détenues avant le PATCH 15 (une par marché) -> identité persistante, horizon NON DÉTERMINÉ."""
    out = []
    for mk, x in sorted(existantes.items()):
        q = Decimal(str(x.get("quantite") or 0))
        if q <= 0:
            continue
        out.append(PositionH(identifiant(mode, mk, "nd", str(x.get("premier_fill") or x.get("ouverture_ms") or "inconnu")),
                             mode, mk, NON_DETERMINE, q, Decimal(str(x.get("cout_eur") or 0)),
                             int(x.get("ouverture_ms") or 0), x.get("strategie")))
    return out


def risque_portefeuille(positions: list[PositionH], prix: dict[str, Decimal], equity: Decimal,
                        limites: Any) -> dict[str, Any]:
    """Exposition totale, par crypto et par horizon, comparée aux plafonds EXISTANTS du propriétaire."""
    expo: dict[str, Decimal] = {}
    par_h: dict[str, Decimal] = {}
    for p in positions:
        v = p.quantite * prix.get(p.marche, Decimal(0))
        expo[p.marche] = expo.get(p.marche, Decimal(0)) + v
        par_h[p.horizon] = par_h.get(p.horizon, Decimal(0)) + v
    total = sum(expo.values(), Decimal(0))
    alertes = []
    if equity > 0:
        if total / equity > limites.max_total_exposure_fraction:
            alertes.append("exposition totale au-dessus du plafond du propriétaire : aucune nouvelle entrée")
        for mk, v in expo.items():
            if v / equity > limites.max_position_fraction * MAX_PAR_CRYPTO:
                alertes.append(f"{mk} : exposition cumulée au-dessus de {MAX_PAR_CRYPTO} × le plafond par position")
    return {"exposition_totale_eur": total, "par_crypto_eur": expo, "par_horizon_eur": par_h,
            "fraction_exposee": (total / equity) if equity > 0 else None, "alertes": alertes,
            "nouvelle_entree_autorisee": not alertes,
            "limites": "plafonds HardLimits existants (aucune tolérance au risque inventée)"}

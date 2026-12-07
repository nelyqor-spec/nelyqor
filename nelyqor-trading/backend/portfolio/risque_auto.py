"""PATCH 25 — GESTION AUTOMATIQUE DU RISQUE (remplace les profils Prudent, Équilibré, Dynamique, Agressif).

Avant : le propriétaire choisissait un profil, appliqué UNIFORMÉMENT à toutes les opportunités de la simulation.
Maintenant : pour CHAQUE opportunité, les paramètres de taille et de prise de risque sont déduits de ce que le moteur
mesure sur elle :

- le score de risque (volatilité, liquidité, régime baissier, anomalie, incertitude : `risk.risk_score`) ;
- la SOLIDITÉ statistique de l'avantage (statistique t au-delà du seuil corrigé des tests multiples) ;
- le RENDEMENT attendu après frais, rapporté au coût aller-retour (un avantage minuscule ne justifie pas une grande
  position, même si son risque est faible).

Ce module ne fait QUE régler la taille et la prise de risque, toujours à l'intérieur de l'enveloppe de l'ancien profil
par défaut « Équilibré » (le plus offensif qui ait jamais été actif par défaut) :

| paramètre                       | risque élevé, avantage juste démontré | risque faible, avantage solide |
|---------------------------------|---------------------------------------|--------------------------------|
| part de Kelly                    | 0,15 (comme Prudent)                  | 0,25 (comme Équilibré)         |
| pénalité de la perte extrême λ   | 0,20 (comme Prudent)                  | 0,10 (comme Équilibré)         |
| pénalité d'incertitude γ         | 0,75 (comme Prudent)                  | 0,50 (comme Équilibré)         |
| plafond de base de la position   | 0,30 (comme Prudent)                  | 0,50 (comme Équilibré)         |
| perte maximale en stress         | 3 % (comme Prudent)                   | 5 % (comme Équilibré)          |

Ce qu'il ne fait JAMAIS :
- abaisser l'exigence statistique (le seuil t reste max(2, seuil corrigé des tests multiples), comme avant) ;
- dépasser les bornes immuables (`config/hard_limits.json`) ni contourner le Guardian, qui contrôle après lui ;
- toucher aux sorties, aux stops posés, au mode réel (qui garde ses paramètres d'origine).
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ..core.num import D
from .profils import Profil

NOM = "automatique"
LIBELLE = "Gestion automatique du risque"
K_MIN = 2.0                      # exigence statistique minimale (celle de l'ancien profil par défaut), jamais abaissée


def _borne(x: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return float(min(hi, max(lo, x)))


@dataclass(frozen=True)
class Evaluation:
    """Ce que le moteur mesure sur une opportunité, avant le dimensionnement."""

    risque: float                # score de risque 0-100 (risk.risk_score)
    t: float | None              # statistique t de l'espérance nette (cycles complets passés)
    seuil_t: float               # seuil t effectif (corrigé des tests multiples)
    esperance_nette: float       # espérance nette par position (frais, écart, glissement déduits)
    cout_aller_retour: float     # coût aller-retour de l'ordre (même formule que les cycles)


def solidite(e: Evaluation) -> float:
    """0 = avantage tout juste démontré (t au seuil), 1 = t au moins au double du seuil."""
    if e.t is None or e.seuil_t <= 0:
        return 0.0
    return _borne((e.t - e.seuil_t) / e.seuil_t)


def facteur_rendement(e: Evaluation) -> float:
    """Le rendement attendu doit JUSTIFIER la taille : pleine taille seulement si l'espérance nette par position atteint
    au moins deux coûts aller-retour ; sinon taille réduite proportionnellement (au moins un quart, la garde statistique
    ayant déjà exigé une espérance positive démontrée)."""
    if e.esperance_nette <= 0:
        return 0.0
    ref = 2 * max(e.cout_aller_retour, 1e-4)
    return _borne(e.esperance_nette / ref, 0.25, 1.0)


def profil_pour(e: Evaluation) -> Profil:
    """Paramètres de taille et de risque de CETTE opportunité (enveloppe Prudent -> Équilibré, voir le tableau)."""
    r = _borne(e.risque / 100)
    s = solidite(e)
    ouverture = s * (1 - r)          # 0 : réglage le plus prudent ; 1 : réglage de l'ancien profil par défaut
    return Profil(
        NOM, LIBELLE, "Taille et risque déterminés pour chaque opportunité",
        "Le robot règle lui-même la taille et la prise de risque de chaque opportunité : risque mesuré, solidité "
        "statistique et rendement attendu après frais. Exigence statistique et bornes immuables inchangées.",
        incertitude_k=K_MIN,
        plafond_base=D(str(round(0.30 + 0.20 * (1 - r), 4))),
        lambda_cvar=round(0.10 + 0.10 * r, 4),
        kelly_fraction=round(0.15 + 0.10 * ouverture, 4),
        gamma_incertitude=round(0.50 + 0.25 * (1 - s), 4),
        perte_stress_max=D(str(round(0.03 + 0.02 * (1 - r), 4))),
        reserve=D("0"), exposition_max=D("1"), risque_max=100.0, refuse_baissier=False,
        t_min_reduit=1.0, arrondi_minimum=True)


def details(e: Evaluation, p: Profil) -> dict[str, Any]:
    """Ce qui est affiché et enregistré avec la décision (transparence)."""
    return {"mode": NOM, "risque": round(e.risque, 2), "solidite_statistique": round(solidite(e), 3),
            "facteur_rendement": round(facteur_rendement(e), 3), "part_kelly": p.kelly_fraction,
            "lambda_cvar": p.lambda_cvar, "gamma_incertitude": p.gamma_incertitude,
            "plafond_base": str(p.plafond_base), "perte_stress_max": str(p.perte_stress_max)}


def description() -> dict[str, Any]:
    """Description affichée dans l'application (onglet Stratégies)."""
    return {"mode": NOM, "libelle": LIBELLE,
            "resume": "Le robot détermine lui-même, pour chaque opportunité, le risque, la solidité statistique, le "
                      "potentiel après frais, la perte possible, la volatilité, la liquidité, le montant et la "
                      "protection.",
            "regles": [
                "Une opportunité plus risquée reçoit un montant plus faible (plafond, part de Kelly et perte maximale "
                "réduits), si son espérance nette démontrée et sa protection le permettent.",
                "Un risque faible ne suffit pas : la taille n'est pleine que si l'espérance nette atteint au moins deux "
                "fois le coût aller-retour.",
                "L'exigence statistique n'est jamais abaissée (seuil t corrigé des tests multiples).",
                "Les bornes immuables du serveur et les contrôles indépendants du Guardian s'appliquent toujours.",
                "Le mode réel reste désactivé ; il garderait de toute façon ses paramètres d'origine.",
            ],
            "enveloppe": {"part_kelly": [0.15, 0.25], "lambda_cvar": [0.10, 0.20], "plafond_base": ["0.30", "0.50"],
                          "perte_stress_max": ["0.03", "0.05"]}}


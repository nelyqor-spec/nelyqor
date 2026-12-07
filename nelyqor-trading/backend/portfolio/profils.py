"""ANCIENS profils de stratégie : Prudent, Équilibré, Dynamique, Agressif.

PATCH 25 : ces profils ne sont PLUS sélectionnables (sélecteur retiré de l'application, commande et route refusées).
La simulation utilise la gestion automatique du risque (`risque_auto.py`), qui réutilise la structure `Profil` avec des
valeurs calculées pour chaque opportunité. Les quatre jeux de valeurs ci-dessous sont CONSERVÉS pour le laboratoire
(comparaison historique avec la gestion automatique) et pour relire l'historique des décisions ; « equilibre » reste
la référence des paramètres d'origine (mode réel). Texte d'origine :

Un profil ne règle QUE la sélectivité et la taille des NOUVELLES entrées de la SIMULATION. Il ne touche jamais :
- les sorties, les stops déjà posés et les protections chez l'échange (positions existantes inchangées) ;
- les bornes immuables (`config/hard_limits.json`) ni les contrôles du Guardian, qui restent appliqués après lui ;
- le mode réel, qui garde toujours les paramètres d'origine (profil « equilibre ») ;
- l'exigence d'un avantage net POSITIF après frais, spread et incertitude : aucun profil ne force de transaction.

« equilibre » reproduit EXACTEMENT les paramètres d'avant cette mise à jour (vérifié par test) : c'est le profil
par défaut, si bien qu'une mise à jour ne change rien au comportement tant que le propriétaire n'a rien choisi.
Les valeurs des autres profils sont des points de départ prudents, NON validés statistiquement (le laboratoire
compare leurs effets sur données inédites) ; elles restent toujours sous les bornes immuables.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from decimal import Decimal
from typing import Any

from ..core.num import D

DEFAULT = "equilibre"
ORDER = ("prudent", "equilibre", "dynamique", "agressif")


@dataclass(frozen=True)
class Profil:
    nom: str
    libelle: str
    accroche: str
    resume: str
    # borne basse prudente de l'espérance nette : moyenne − k × erreur type (k plus petit = moins exigeant)
    incertitude_k: float
    # plafond de position = equity × base × (1 − risque/100)² × confiance/100
    plafond_base: Decimal
    # objectif J(f) : pénalité de la perte moyenne extrême (CVaR 95 %) et part de Kelly
    lambda_cvar: float
    kelly_fraction: float
    # pénalité d'incertitude de l'estimation dans J(f) (gamma × incertitude relative × f)
    gamma_incertitude: float
    # perte maximale tolérée sur une position en scénario de stress, en part de l'equity
    perte_stress_max: Decimal
    # trésorerie gardée en euros (jamais sous la réserve immuable de hard_limits.json)
    reserve: Decimal
    # exposition totale maximale (jamais au-dessus de la borne immuable)
    exposition_max: Decimal
    # score de risque (expérimental, 0-100) au-delà duquel une entrée est REFUSÉE (100 = jamais pour ce motif)
    risque_max: float
    # refuser les entrées quand le régime du marché est baissier
    refuse_baissier: bool
    # PATCH 4 — gestion ACTIVE du risque (simulation) : une espérance nette POSITIVE mais incertaine n'est plus refusée
    # d'office ; elle reçoit une taille RÉDUITE, proportionnée à sa solidité statistique t = moyenne / erreur type.
    # None = refus en dessous de `incertitude_k` (comportement d'origine). Une espérance négative reste toujours refusée.
    t_min_reduit: float | None = None
    taille_reduite_min: float = 0.25   # part de la taille pleine accordée au seuil t_min_reduit
    # arrondir au minimum Bitvavo un montant calculé ≥ 50 % de ce minimum, si TOUS les plafonds durs le permettent
    arrondi_minimum: bool = False

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        return {k: (str(v) if isinstance(v, Decimal) else v) for k, v in d.items()}


PROFILS: dict[str, Profil] = {
    "prudent": Profil(
        "prudent", "Prudent", "Peu d'achats, petites positions", "Peu d'entrées, petites positions, beaucoup d'euros gardés. Refuse les marchés "
        "baissiers et les signaux à risque élevé.",
        incertitude_k=2.5, plafond_base=D("0.30"), lambda_cvar=0.2, kelly_fraction=0.15, gamma_incertitude=0.75,
        perte_stress_max=D("0.03"), reserve=D("0.30"), exposition_max=D("0.60"), risque_max=60.0,
        refuse_baissier=True, t_min_reduit=None, arrondi_minimum=False),
    "equilibre": Profil(
        "equilibre", "Équilibré", "Réglages d'origine du robot", "Paramètres d'origine du robot : exigence d'un avantage net prudent, taille "
        "réduite quand le risque monte.",
        incertitude_k=2.0, plafond_base=D("0.5"), lambda_cvar=0.1, kelly_fraction=0.25, gamma_incertitude=0.5,
        perte_stress_max=D("0.05"), reserve=D("0"), exposition_max=D("1"), risque_max=100.0,
        refuse_baissier=False, t_min_reduit=1.0, arrondi_minimum=True),
    "dynamique": Profil(
        "dynamique", "Dynamique", "Plus d'achats, positions plus grandes", "Accepte des signaux un peu moins certains et des positions plus grandes, "
        "toujours avec un avantage net positif après frais.",
        incertitude_k=1.5, plafond_base=D("0.6"), lambda_cvar=0.07, kelly_fraction=0.35, gamma_incertitude=0.35,
        perte_stress_max=D("0.065"), reserve=D("0"), exposition_max=D("1"), risque_max=100.0,
        refuse_baissier=False, t_min_reduit=0.5, arrondi_minimum=True),
    "agressif": Profil(
        "agressif", "Agressif", "Exigence minimale, pertes plus fortes possibles", "Exigence statistique la plus basse et positions les plus grandes autorisées par "
        "les bornes immuables. Pertes plus fortes possibles. Aucune transaction n'est forcée.",
        incertitude_k=1.0, plafond_base=D("0.7"), lambda_cvar=0.05, kelly_fraction=0.5, gamma_incertitude=0.25,
        perte_stress_max=D("0.08"), reserve=D("0"), exposition_max=D("1"), risque_max=100.0,
        refuse_baissier=False, t_min_reduit=0.0, arrondi_minimum=True),
}

LIMITES_COMMUNES = [
    "Les stops et protections des positions déjà ouvertes ne changent jamais avec le profil.",
    "Les bornes immuables du serveur (taille maximale d'une position, exposition, réserve, montant d'un ordre, "
    "nombre d'achats simultanés) s'appliquent à tous les profils.",
    "Un achat exige toujours une espérance nette POSITIVE après frais et écart de prix ; si elle est incertaine, le "
    "montant est réduit (sauf profil Prudent, qui refuse) au lieu d'un refus systématique.",
    "Le profil ne concerne que la simulation : le mode réel garde les paramètres d'origine.",
    "Ces réglages ne sont pas validés statistiquement : un profil plus offensif peut perdre davantage.",
]


def get(nom: str | None) -> Profil:
    return PROFILS.get(str(nom or DEFAULT), PROFILS[DEFAULT])


def catalogue() -> list[dict[str, Any]]:
    return [PROFILS[n].to_dict() for n in ORDER]

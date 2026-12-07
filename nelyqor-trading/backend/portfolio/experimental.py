"""PATCH 25 — MODE EXPÉRIMENTAL de la simulation (DÉSACTIVÉ par défaut ; activable par le propriétaire seulement).

But : le portefeuille étant fictif, tester EN CONDITIONS RÉELLES de marché des signaux prometteurs que la garde
principale refuse faute d'historique suffisant (moins de 20 cycles sur ce marché, ou t sous le seuil corrigé), pour
MESURER leur qualité après frais — sans abaisser la garde du moteur principal.

Règles (pré-enregistrées, non ajustées sur les résultats) :
- uniquement en SIMULATION, uniquement si le propriétaire a activé le mode ; jamais en réel ;
- uniquement pour un signal dont le SEUL motif de refus est statistique (historique ou t) : un refus par le risque,
  les filtres, les protections, la trésorerie, une position existante ou le Guardian n'est jamais contourné ;
- il faut une espérance a posteriori POSITIVE avec une probabilité ≥ 80 % (modèle hiérarchique mutualisant la même
  stratégie sur les autres marchés : `garde_bayes`, plancher prudent τ² = σ²/50) ;
- petite position : le minimum de Bitvavo (ou le minimum protégeable par un stop), multiplié au plus par 2 quand
  l'incertitude diminue (probabilité 80 % -> × 1 ; 95 % ou plus -> × 2) : le risque est proportionné à l'incertitude ;
- budget expérimental : au plus 10 % du capital fictif engagé à la fois, au plus 3 positions expérimentales ouvertes ;
- perte au stop (frais et glissement compris) ≤ 1 % du capital fictif ;
- l'ordre suit EXACTEMENT le chemin d'un achat ordinaire : contrôles préalables, Guardian indépendant, bornes
  immuables, stop posé ; la transaction est MARQUÉE expérimentale (décision, journal dédié) et analysée à part.
Aucun achat n'est créé pour augmenter le nombre de transactions : sans signal d'une stratégie active ET sans
espérance a posteriori démontrée à 80 %, rien n'est acheté.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from decimal import ROUND_UP, Decimal
from typing import Any

import numpy as np

from ..core.num import D
from . import garde_bayes as GB

CLE_REGLAGE = "mode_experimental_simulation"
CLE_JOURNAL = "experimental_journal_simulation"
MOTIFS_STATISTIQUES = ("cycles complets passés", "avantage net non démontré")


@dataclass(frozen=True)
class ReglesExperimentales:
    proba_min: float = 0.80
    budget_fraction: Decimal = D("0.10")
    positions_max: int = 3
    multiple_max: float = 2.0
    perte_max_fraction: Decimal = D("0.01")
    bayes: GB.ReglesBayes = GB.ReglesBayes(z=0.8416)    # P(μ > 0) ≥ 80 %


REGLES = ReglesExperimentales()
METHODE = "mode expérimental (PATCH 25)"


@dataclass
class ContexteExperimental:
    """Transmis par le moteur à `DecisionEngine.evaluate_entry` quand le mode expérimental est ACTIF (simulation)."""

    loi_pour: Callable[[str, str], dict[str, Any] | None]   # (stratégie, marché exclu) -> loi commune ou None
    engage: Decimal                                          # euros engagés dans les positions expérimentales
    positions: int                                           # positions expérimentales ouvertes


def refus_seulement_statistique(raisons: list[str]) -> bool:
    """Vrai si le DERNIER motif de refus est la garde statistique (historique ou t), et aucun autre motif."""
    if not raisons:
        return False
    autres = [r for r in raisons if not any(m in r for m in MOTIFS_STATISTIQUES)]
    return len(autres) == 0


class Mutualisation:
    """Statistiques suffisantes (effectif, moyenne, somme des carrés) des cycles complets TERMINÉS de chaque stratégie
    sur chaque marché (historique horaire du moteur). Mises à jour par petits lots (coût borné), seulement quand le mode
    expérimental est actif."""

    def __init__(self) -> None:
        self.stats: dict[str, dict[str, tuple[int, float, float]]] = {}
        self.maj_ms: dict[str, int] = {}

    def maj(self, strategies: list[Any], candles: dict[str, Any], marches: list[str], now_ms: int,
            lot: int = 5) -> int:
        from ..strategies.cycle import Regles, simuler

        a_faire = sorted(marches, key=lambda m: self.maj_ms.get(m, 0))[:lot]
        for mk in a_faire:
            df = candles.get(mk)
            if df is None or len(df) < 250:
                continue
            for s in strategies:
                net = np.asarray([c["net"] for c in simuler(df, s.signals(df), Regles(), fin=len(df) - 1)], dtype=float)
                st = self.stats.setdefault(s.name, {})
                st[mk] = (len(net), float(net.mean()) if len(net) else 0.0,
                          float(((net - net.mean()) ** 2).sum()) if len(net) else 0.0)
            self.maj_ms[mk] = now_ms
        return len(a_faire)

    def loi(self, strategie: str, exclure: str) -> dict[str, Any] | None:
        st = {m: v for m, v in self.stats.get(strategie, {}).items() if m != exclure}
        if not st:
            return None
        n = np.array([v[0] for v in st.values()], dtype=float)
        moy = np.array([v[1] for v in st.values()], dtype=float)
        ss = np.array([v[2] for v in st.values()], dtype=float)
        return GB.loi_commune_stats(n, moy, ss, REGLES.bayes.n_equiv_max)

    def resume(self) -> dict[str, Any]:
        return {"strategies": {s: {"marches": len(v), "cycles": int(sum(x[0] for x in v.values()))}
                               for s, v in self.stats.items()}, "marches_a_jour": len(self.maj_ms)}


def evaluer(n_marche: int, moyenne_marche: float, loi: dict[str, Any] | None) -> dict[str, Any]:
    """Décision expérimentale (sans montant) : espérance a posteriori positive avec probabilité ≥ 80 %."""
    r = REGLES
    if loi is None or loi["n_total"] < r.bayes.n_min_total or loi["marches"] < r.bayes.marches_min:
        return {"accepte": False, "raison": "mode expérimental : mutualisation insuffisante (cycles ou marchés)"}
    post = GB.a_posteriori_resume(int(n_marche), float(moyenne_marche), loi)
    if post["moyenne"] <= 0 or post["proba_positive"] < r.proba_min:
        return {"accepte": False, "posteriori": post,
                "raison": f"mode expérimental : probabilité d'une espérance positive {post['proba_positive']:.0%} "
                          f"< {r.proba_min:.0%}"}
    return {"accepte": True, "posteriori": post, "loi": {k: loi[k] for k in ("mu0", "tau2", "n_total", "marches")},
            "raison": f"mode expérimental : espérance a posteriori {post['moyenne']:.4f} positive avec probabilité "
                      f"{post['proba_positive']:.0%}"}


def montant(minimum: Decimal, proba: float, equity: Decimal, engage_exp: Decimal, positions_exp: int,
            perte_frac_stop: float) -> tuple[Decimal, str | None]:
    """Petite position : minimum × (1 à 2 selon la probabilité), bornée par le budget expérimental, le nombre de
    positions et la perte au stop. Renvoie (montant, motif du refus ou None)."""
    r = REGLES
    if positions_exp >= r.positions_max:
        return D(0), f"mode expérimental : déjà {positions_exp} positions expérimentales (maximum {r.positions_max})"
    mult = 1.0 + (r.multiple_max - 1.0) * min(1.0, max(0.0, (proba - r.proba_min) / (0.95 - r.proba_min)))
    m = (minimum * D(str(round(mult, 4)))).quantize(D("0.01"), rounding=ROUND_UP)
    reste = equity * r.budget_fraction - engage_exp
    if m > reste:
        m = reste.quantize(D("0.01"))
    if m < minimum:
        return D(0), (f"mode expérimental : budget insuffisant (minimum {minimum:.2f} € ; {engage_exp:.2f} € déjà "
                      f"engagés sur {equity * r.budget_fraction:.2f} €)")
    if m * D(str(perte_frac_stop)) > equity * r.perte_max_fraction:
        return D(0), "mode expérimental : perte au stop supérieure à 1 % du capital fictif"
    return m, None


def invariants(d: dict[str, Any]) -> str | None:
    """Invariants d'une proposition expérimentale, revérifiés juste avant la soumission."""
    e = d.get("experimental") or {}
    if not e:
        return "proposition expérimentale sans trace"
    if float(e.get("proba_positive") or 0) < REGLES.proba_min or float(e.get("esperance_posteriori") or 0) <= 0:
        return "espérance a posteriori non démontrée à 80 %"
    stop, ref = d.get("stop"), d.get("prix_reference_achat")
    if stop is None or ref is None or not 0 < float(stop) < float(ref):
        return "stop non situé sous le prix d'entrée"
    return None


def bilan(journal: list[dict[str, Any]], cycles: list[dict[str, Any]], fenetre_ms: int = 15 * 60_000) -> dict[str, Any]:
    """Analyse APRÈS FRAIS des positions expérimentales : chaque entrée du journal est rattachée au cycle d'achat-vente
    du même marché ouvert dans les 15 min suivant la décision (`api/activite.cycles`). Résultats réels de la simulation,
    jamais extrapolés ; peu de positions = conclusion impossible (affiché comme tel)."""
    lignes: list[dict[str, Any]] = []
    for e in journal:
        c = next((c for c in cycles if c["marche"] == e.get("marche")
                  and 0 <= int(c["ouverture_ms"]) - int(e.get("ts") or 0) <= fenetre_ms), None)
        res = c.get("resultat_eur") if c else None
        lignes.append({**e, "statut": "non exécutée" if c is None else ("ouverte" if c.get("cloture_ms") is None
                                                                       else "clôturée"),
                       "resultat_net_eur": float(res) if res is not None else None,
                       "rendement_net": float(c["rendement"]) if c and c.get("rendement") is not None else None,
                       "frais_eur": float(c["frais_eur"]) if c else None})
    closes = [x for x in lignes if x["statut"] == "clôturée"]
    tot = sum(x["resultat_net_eur"] or 0.0 for x in closes)
    return {"positions": len(lignes), "cloturees": len(closes), "ouvertes": sum(x["statut"] == "ouverte" for x in lignes),
            "resultat_net_eur": round(tot, 2), "gagnantes": sum((x["resultat_net_eur"] or 0) > 0 for x in closes),
            "rendement_net_moyen": (round(float(np.mean([x["rendement_net"] for x in closes])), 5) if closes else None),
            "conclusion": ("trop peu de positions clôturées pour conclure (moins de 30)" if len(closes) < 30 else
                           "échantillon suffisant pour une première lecture ; à confirmer avant toute adoption"),
            "lignes": lignes[-100:]}

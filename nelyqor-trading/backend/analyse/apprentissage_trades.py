"""PATCH 27 — analyse d'apprentissage des positions CLÔTURÉES (observation, aucune modification de stratégie).

Complète le retour d'expérience (retour.py, perte normale/anormale par rapport à ce que la stratégie annonçait) par la
lecture du prix AUTOUR de la position, sur les bougies 1 h réelles du moteur :
- achat réussi / achat perdant (net de frais) ;
- vente prématurée : après la vente, le prix est monté d'au moins 2 % de plus (dans les 24 h) que ce que la vente a
  rapporté (au-delà des frais d'un nouvel aller-retour) ;
- vente tardive : la position a été, à un moment, en gain net d'au moins 1,5 % et a fini en perte ;
- mauvais moment d'entrée : le prix est d'abord descendu d'au moins 3 % puis la position a fini en perte, OU le prix a
  baissé tout de suite puis remonté au-dessus de l'entrée après la sortie (timing) ;
- frais excessifs : les frais dépassent la moitié du mouvement de prix brut absolu ;
- stratégie inadaptée : la perte est arrivée dans une situation où la stratégie n'avait pas d'avantage (structure de
  marché à l'achat contraire, quand elle est enregistrée).
Une position perdante n'est PAS automatiquement une erreur : sans un des motifs ci-dessus, c'est une « perte dans
l'aléa ». Les bougies manquantes rendent le motif « non évaluable » plutôt que d'en inventer un.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from typing import Any

import pandas as pd

H = 3_600_000
APRES_H = 24
SEUIL_PREMATURE = 0.02
SEUIL_TARDIVE = 0.015
SEUIL_TIMING = 0.03


def _fenetre(df: pd.DataFrame | None, debut: int, fin: int) -> pd.DataFrame | None:
    if df is None or len(df) == 0:
        return None
    idx = df.index.astype("int64")
    w = df[(idx >= debut) & (idx < fin)]
    return w if len(w) else None


def analyser_position(t: Any, df: pd.DataFrame | None, frais_taux: float = 0.0025,
                      structure: dict[str, Any] | None = None) -> dict[str, Any]:
    """Motifs d'apprentissage d'un aller-retour fermé (objet Trade de learning.bilan)."""
    net = float(t.net_pnl_eur)
    cout = float(t.cost_eur) or 1e-12
    prix_achat = cout / float(t.qty) if t.qty else None
    prix_vente = float(t.proceeds_eur) / float(t.qty) if t.qty else None
    motifs: list[str] = []
    non_evaluable: list[str] = []
    brut = abs(float(t.gross_pnl_eur))
    if float(t.fees_eur) > 0.5 * brut and float(t.fees_eur) > 0:
        motifs.append("frais excessifs")
    pendant = _fenetre(df, int(t.entry_ts) - int(t.entry_ts) % H, int(t.exit_ts) + 1)
    apres = _fenetre(df, int(t.exit_ts) - int(t.exit_ts) % H + H, int(t.exit_ts) + APRES_H * H + 1)
    if prix_achat and pendant is not None:
        meilleur = float(pendant["high"].max()) * (1 - frais_taux) / prix_achat - 1
        pire = float(pendant["low"].min()) / prix_achat - 1
        if net < 0 and meilleur >= SEUIL_TARDIVE:
            motifs.append("vente tardive (gain net disponible puis perdu)")
        if net < 0 and pire <= -SEUIL_TIMING and meilleur < 0.005:
            motifs.append("mauvais moment d'entrée (baisse immédiate, jamais en gain)")
    else:
        non_evaluable.append("bougies de la période de détention indisponibles")
    if prix_vente and apres is not None and len(apres) >= APRES_H // 2:
        hausse = float(apres["high"].max()) / prix_vente - 1
        if hausse >= SEUIL_PREMATURE + 2 * frais_taux:
            motifs.append("vente prématurée (le prix a continué de monter après la vente)")
        if net < 0 and prix_achat and float(apres["close"].iloc[-1]) > prix_achat * (1 + 2 * frais_taux):
            motifs.append("mauvais moment (le marché est remonté au-dessus de l'entrée après la sortie)")
    else:
        non_evaluable.append("bougies après la vente encore insuffisantes (24 h)")
    if net < 0 and structure and structure.get("tendance_1h") == "baissière":
        motifs.append("stratégie inadaptée (achat contre une tendance horaire baissière)")
    resultat = "achat réussi" if net > 0 else "achat perdant"
    if net <= 0 and not motifs:
        verdict = "perte dans l'aléa : pas une erreur identifiable"
    elif net > 0 and not motifs:
        verdict = "réussite"
    else:
        verdict = "à étudier : " + ", ".join(motifs)
    return {"marche": t.market, "strategie": t.strategy, "entree_ms": int(t.entry_ts), "sortie_ms": int(t.exit_ts),
            "net_eur": round(net, 4), "net_pct": round(net / cout, 6), "frais_eur": round(float(t.fees_eur), 4),
            "resultat": resultat, "motifs": motifs, "non_evaluable": non_evaluable, "verdict": verdict}


def analyser(trades: list[Any], bougies: dict[str, pd.DataFrame], structures: dict[tuple[str, int], Any] | None = None,
             limite: int = 300) -> dict[str, Any]:
    """Synthèse par stratégie et par motif ; les 60 dernières analyses. Observation : rien n'est appliqué."""
    structures = structures or {}
    lignes = [analyser_position(t, bougies.get(t.market), structure=structures.get((t.market, int(t.entry_ts))))
              for t in trades[-limite:]]
    par_strat: dict[str, Counter[str]] = defaultdict(Counter)
    for x in lignes:
        c = par_strat[x["strategie"]]
        c[x["resultat"]] += 1
        for m in x["motifs"]:
            c[m] += 1
        if x["verdict"].startswith("perte dans l'aléa"):
            c["perte dans l'aléa"] += 1
    total = Counter[str]()
    for c in par_strat.values():
        total.update(c)
    return {"n": len(lignes), "total": dict(total), "par_strategie": {k: dict(v) for k, v in par_strat.items()},
            "dernieres": lignes[-60:][::-1],
            "note": ("Observation seulement : une perte n'est pas automatiquement une erreur ; aucune stratégie active "
                     "n'est modifiée automatiquement. Seuils : vente prématurée +2 % après frais en 24 h, vente "
                     "tardive après +1,5 % net disponible, mauvais moment −3 % sans jamais être en gain.")}

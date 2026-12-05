"""PATCH 15 (contre-expertise) — comptabilité de PORTEFEUILLE du laboratoire.

Remplace la « courbe » obtenue en additionnant des rendements divisés par le nombre de marchés, qui ne représentait pas
un capital limité. Ici, un capital unique (100 € ou 500 €) :
- positions SIMULTANÉES sur plusieurs marchés, une seule par stratégie et par marché ;
- capital disponible et immobilisé suivis à chaque événement ; taille = fraction de la valeur ACTUELLE du portefeuille
  (gains réinvestis, capital réduit après les pertes) dans les plafonds du propriétaire (HardLimits) ;
- frais, écart et glissement : ceux des cycles (`cycle.simuler`, mêmes règles que le moteur) ;
- minimum d'ordre Bitvavo (5 €) : une position trop petite n'est PAS ouverte (jamais arrondie vers le haut) ;
- valeur du portefeuille à CHAQUE bougie (positions valorisées à la clôture) ; baisse maximale sur cette valeur ;
- positions encore ouvertes en fin d'étude : valorisées à la dernière clôture MOINS les coûts de sortie, signalées ;
- coût d'hébergement présenté dans un bilan ÉCONOMIQUE distinct, jamais mélangé à la performance de trading.

Approximation déclarée : les cycles candidats viennent de `cycle.simuler` marché par marché ; une opportunité refusée
faute de capital n'est pas remplacée par un autre signal pendant la durée qu'elle aurait occupée (prudent : aucune
opportunité supplémentaire n'est créée).
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import numpy as np
import pandas as pd

from ..research.backtest import Trade
from ..strategies.base import Signals
from ..strategies.cycle import Regles, simuler

MIN_ORDRE_EUR = 5.0           # minimum d'ordre Bitvavo en EUR (marchés -EUR)
HEBERGEMENT_EUR_MOIS = 7.19   # coût du serveur (NELYQOR_HOSTING_EUR) — bilan économique seulement
MOIS_MS = 30.44 * 86_400_000


@dataclass(frozen=True)
class Parametres:
    capital: float = 100.0
    fraction_position: float = 0.25     # part de la valeur du portefeuille par position (≤ plafond du propriétaire)
    exposition_max: float = 0.90
    reserve: float = 0.05
    max_positions: int = 4
    min_ordre: float = MIN_ORDRE_EUR

    @classmethod
    def depuis_limites(cls, capital: float, limites: Any) -> Parametres:
        return cls(capital=capital, fraction_position=float(limites.max_position_fraction),
                   exposition_max=float(limites.max_total_exposure_fraction),
                   reserve=float(limites.min_reserve_fraction))


def simuler_portefeuille(data: dict[str, pd.DataFrame], signaux: dict[str, Signals], regles: Regles,
                         p: Parametres, debut: int | None = None, fin: int | None = None) -> dict[str, Any]:
    """`debut`/`fin` : horodatages (ms) des signaux pris en compte ; les données antérieures servent à la chauffe."""
    marches = sorted(m for m in data if len(data[m]))
    idx = sorted(set().union(*(set(data[m].index.astype("int64")) for m in marches))) if marches else []
    if not idx:
        return {"disponible": False}
    T = np.asarray(idx, dtype="int64")
    pos_t = {t: k for k, t in enumerate(idx)}
    cand: list[dict[str, Any]] = []
    fin_ouvertes: list[dict[str, Any]] = []
    for m in marches:
        df = data[m]
        ts = df.index.to_numpy(dtype="int64")
        i0 = int(np.searchsorted(ts, debut)) if debut is not None else 0
        i1 = int(np.searchsorted(ts, fin)) if fin is not None else len(df)
        ouv: list[dict[str, Any]] = []
        for c in simuler(df, signaux[m], regles, i0, i1, ouvertes=ouv):
            cand.append({**c, "marche": m, "t_entree": int(ts[c["entree"]]), "t_sortie": int(ts[c["sortie"]]),
                         "force": float(signaux[m].strength[c["signal"]])})
        for o in ouv:
            if i0 <= o["signal"] < i1:
                cl = df["close"].to_numpy(float)
                dern = int(np.flatnonzero(~np.isnan(cl))[-1])
                fin_ouvertes.append({**o, "marche": m, "t_entree": int(ts[o["entree"]]), "ouverte": True,
                                     "px_valorisation": float(cl[dern]) * (1 - regles.demi_ecart - regles.glissement),
                                     "force": float(signaux[m].strength[o["signal"]])})
    evenements: list[tuple[int, int, dict[str, Any]]] = []      # (temps, 0/2 = sortie, 1 = entrée, position)
    for c in cand + fin_ouvertes:
        evenements.append((c["t_entree"], 1, c))
        if not c.get("ouverte"):
            # stop touché dans la bougie même de l'entrée : la sortie suit l'entrée (2), sinon elle passe avant (0)
            evenements.append((c["t_sortie"], 0 if c["t_sortie"] > c["t_entree"] else 2, c))
    evenements.sort(key=lambda e: (e[0], e[1], -e[2]["force"]))
    cash = p.capital
    ouvertes: dict[int, dict[str, Any]] = {}
    trades: list[Trade] = []
    refus = {"capital_insuffisant": 0, "minimum_bitvavo": 0, "positions_max": 0, "marche_deja_detenu": 0}
    frais_tot = 0.0
    qte_bar: dict[str, np.ndarray] = {m: np.zeros(len(idx)) for m in marches}
    closes = {m: data[m]["close"].reindex(idx).ffill().to_numpy(float) for m in marches}

    def valeur(t: int) -> float:
        k = pos_t[t]
        return cash + sum(x["qte"] * float(np.nan_to_num(closes[x["marche"]][k])) for x in ouvertes.values())

    for t, sens, c in evenements:
        if sens != 1:
            x = ouvertes.pop(id(c), None)
            if x is None:
                continue
            produit = x["qte"] * c["px_sortie"] * (1 - regles.frais)
            f = x["qte"] * c["px_sortie"] * regles.frais
            cash += produit
            frais_tot += f
            x["frais"] += f
            trades.append(Trade(c["marche"], c["t_entree"], c["t_sortie"], c["px_entree"], c["px_sortie"], x["qte"],
                                x["cout"], produit, x["frais"], c["raison"], c["barres"]))
            continue
        if any(o["marche"] == c["marche"] for o in ouvertes.values()):
            refus["marche_deja_detenu"] += 1
            continue
        if len(ouvertes) >= p.max_positions:
            refus["positions_max"] += 1
            continue
        v = valeur(t)
        expo = v - cash
        montant = min(v * p.fraction_position, cash - v * p.reserve, v * p.exposition_max - expo)
        if montant < p.min_ordre:
            refus["minimum_bitvavo" if cash - v * p.reserve >= p.min_ordre else "capital_insuffisant"] += 1
            continue
        qte = montant / (c["px_entree"] * (1 + c["frais_entree"]))
        f = montant - qte * c["px_entree"]
        cash -= montant
        frais_tot += f
        ouvertes[id(c)] = {"marche": c["marche"], "qte": qte, "cout": montant, "frais": f, "c": c}
        k0 = pos_t[t]
        k1 = pos_t[c["t_sortie"]] if not c.get("ouverte") else len(idx)
        qte_bar[c["marche"]][k0:k1] += qte
    # valeur à chaque bougie : espèces + positions à la clôture (dernier cours connu pendant un trou de données)
    flux = np.zeros(len(idx))
    for tr in trades:
        flux[pos_t[tr.entry_ts]] -= tr.cost_eur
        flux[pos_t[tr.exit_ts]] += tr.proceeds_eur
    for x in ouvertes.values():
        flux[pos_t[x["c"]["t_entree"]]] -= x["cout"]
    especes = p.capital + np.cumsum(flux)
    positions = sum((qte_bar[m] * np.nan_to_num(closes[m]) for m in marches), np.zeros(len(idx)))
    valeur_serie = especes + positions
    # fin d'étude : positions ouvertes valorisées à la dernière clôture MOINS les coûts de sortie
    latent = sum(x["qte"] * x["c"]["px_valorisation"] * (1 - regles.frais) for x in ouvertes.values())
    final = float(cash + latent)
    pic = np.maximum.accumulate(valeur_serie)
    dd = float(np.min(valeur_serie / pic - 1)) if len(valeur_serie) else 0.0
    t0 = int(debut) if debut is not None else int(T[0])
    t1 = int(fin) if fin is not None else int(T[-1])
    mois = max(0.0, (t1 - t0) / MOIS_MS)
    k0 = int(np.searchsorted(T, t0))
    expo = float(np.mean(positions[k0:] / np.where(valeur_serie[k0:] > 0, valeur_serie[k0:], np.nan))) if k0 < len(T) else 0.0
    return {
        "disponible": True, "capital_initial": p.capital, "valeur_finale": final,
        "resultat_eur": final - p.capital, "rendement": final / p.capital - 1, "baisse_max": dd,
        "frais_eur": frais_tot, "positions_cloturees": len(trades), "positions_ouvertes_fin": len(ouvertes),
        "valeur_latente_fin": latent, "cout_positions_ouvertes_fin": sum(x["cout"] for x in ouvertes.values()),
        "frais_positions_ouvertes_fin": sum(x["frais"] for x in ouvertes.values()), "refus": refus, "exposition_moyenne": expo,
        "trades": trades, "valeur": pd.Series(valeur_serie, index=pd.Index(T)),
        "bilan_economique": {"mois": round(mois, 2), "hebergement_eur": round(mois * HEBERGEMENT_EUR_MOIS, 2),
                             "resultat_trading_eur": final - p.capital,
                             "resultat_apres_hebergement_eur": final - p.capital - round(mois * HEBERGEMENT_EUR_MOIS, 2),
                             "note": "hébergement présenté séparément : il ne fait pas partie de la performance de trading"},
    }

"""PATCH 15 (contre-expertise) — comptabilité de PORTEFEUILLE du laboratoire.

Remplace la « courbe » obtenue en additionnant des rendements divisés par le nombre de marchés, qui ne représentait pas
un capital limité. Ici, un capital unique (100 € ou 500 €) :
- positions SIMULTANÉES sur plusieurs marchés, une seule par stratégie et par marché ;
- capital disponible et immobilisé suivis à chaque événement ; taille = fraction de la valeur ACTUELLE du portefeuille
  (gains réinvestis, capital réduit après les pertes) dans les plafonds du propriétaire (HardLimits) ;
- frais, écart et glissement : ceux des cycles (`cycle.simuler`, mêmes règles que le moteur) ;
- minimum d'ordre à l'achat : comparer les 5 € de notionnel hors frais au budget après commission ;
  une position trop petite n'est PAS ouverte (jamais arrondie vers le haut) ;
- si une demi-position au prix d'entrée après écart/glissement est sous le minimum de revente, utiliser
  le cycle standard entier : ni vente partielle fictive ni remontée du stop. Approximation en notionnel
  sans précision de lot, sans garantie d'exécution sous un stop traversé ;
- valeur du portefeuille à CHAQUE bougie (positions valorisées à la clôture) ; baisse maximale sur cette valeur ;
- positions encore ouvertes en fin d'étude : valorisées à la dernière clôture MOINS les coûts de sortie, signalées ;
- coût d'hébergement présenté dans un bilan ÉCONOMIQUE distinct, jamais mélangé à la performance de trading.

Approximation déclarée : les cycles candidats viennent de `cycle.simuler` marché par marché ; une opportunité refusée
faute de capital n'est pas remplacée par un autre signal pendant la durée qu'elle aurait occupée (prudent : aucune
opportunité supplémentaire n'est créée). Si un cycle partiel est converti en standard, la liste initiale
des signaux candidats reste fixe, et les candidats encore en position sur ce marché sont refusés.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from hashlib import sha256
from heapq import heappop, heappush
from itertools import count
from math import fsum
from typing import Any

import numpy as np
import pandas as pd

from ..features.indicators import atr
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
                         p: Parametres, debut: int | None = None, fin: int | None = None, *,
                         departage: str = "alphabetique", graine: int = 0,
                         pas_ms: int | None = None, marge_stop: float | None = None,
                         audit_candidats: bool = False, fronts_independants: bool = False,
                         partage_egalites: bool = False) -> dict[str, Any]:
    """`debut` borne les signaux, `fin` borne aussi les données et le portefeuille.
    Les timestamps d'ouverture sont strictement inférieurs à `fin` ; si
    `pas_ms` est connu, seule une bougie terminée au plus tard à `fin` est
    observable. Sans pas explicite, appeler avec une limite de début de bougie.
    `departage` teste l'allocation. `audit_candidats` expose les décisions
    du portefeuille sur les candidats pré-calculés uniquement.
    `partage_egalites` est un témoin laboratoire désactivé : débits égaux
    pour un groupe d'achats marché à même heure/force, sinon abstention
    collective si places ou minima insuffisants. Aucun ordre réel.
    `fronts_independants` est une variante labo désactivée par défaut : un
    nouveau front de signal marché/standard est testé à son ouverture prévue
    même si un cycle précédent a été refusé. Pas d'ordre limité ni de promesse
    d'exécution ; le portefeuille décide de l'admissibilité à l'ouverture.
    Avec `marge_stop` en laboratoire, vérifier le minimum notionnel au prix du stop initial,
    après coût de prix simulé et avec cette marge relative. Ne présume pas le fill lors d'un gap,
    la validité en quantité/lot, ni une exception Bitvavo lors d'une vente totale.
    """
    if partage_egalites and (regles.ordre != "marche" or pas_ms is None or pas_ms <= 0):
        raise ValueError("partage des égalités : ordres au marché et horloge explicite requis")
    if fronts_independants and (regles.ordre != "marche" or regles.sortie != "standard"
                               or not regles.renouvellement or pas_ms is None or pas_ms <= 0):
        raise ValueError("fronts indépendants : marché, sortie standard, renouvellement et horloge requis")
    if marge_stop is not None and (not np.isfinite(marge_stop) or marge_stop < 0):
        raise ValueError("marge du stop invalide")
    if departage not in {"alphabetique", "inverse", "aleatoire"}:
        raise ValueError(f"départage inconnu : {departage}")
    if fin is not None:
        # Trancher avant ATR, scénarios, recalcul sans partiel, chronologie et
        # marks ; couper uniquement les signaux laisse des fills et du PnL futurs.
        data = {
            m: df.loc[(df.index.astype("int64") <= fin - pas_ms) if pas_ms is not None
                      else (df.index.astype("int64") < fin)]
            for m, df in data.items()
        }
    marches = sorted(m for m in data if len(data[m]))
    idx = sorted(set().union(*(set(data[m].index.astype("int64")) for m in marches))) if marches else []
    if not idx:
        return {"disponible": False}
    T = np.asarray(idx, dtype="int64")
    pos_t = {t: k for k, t in enumerate(idx)}
    cand: list[dict[str, Any]] = []
    fin_ouvertes: list[dict[str, Any]] = []
    indeterminees = {}
    timestamps = {m: data[m].index.to_numpy(dtype="int64") for m in marches}
    facteur_sortie = 1 - regles.demi_ecart - regles.glissement

    def emballer(c: dict[str, Any], m: str) -> dict[str, Any]:
        ts = timestamps[m]
        v = c["partiel"]
        d = {**c, "marche": m, "t_entree": int(ts[c["entree"]]),
             "t_partiel": int(ts[v["barre"]]) if v is not None else None,
             "force": float(signaux[m].strength[c["signal"]])}
        if "sortie" in c:
            d["t_sortie"] = int(ts[c["sortie"]])
        else:
            d["ouverte"] = True
            cl = data[m]["close"].to_numpy(float)
            dern = int(np.flatnonzero(~np.isnan(cl))[-1])
            d["px_valorisation"] = float(cl[dern]) * facteur_sortie
        return d

    for m in marches:
        df, ts = data[m], timestamps[m]
        i0 = int(np.searchsorted(ts, debut)) if debut is not None else 0
        i1 = len(df)
        ouv: list[dict[str, Any]] = []
        compteurs: dict[str, int] = {}
        sig = signaux[m]
        if fronts_independants and i0 < i1:
            high, low, close = (df[k].to_numpy(dtype=float) for k in ("high", "low", "close"))
            volatilite = atr(high, low, close)
            # Même réarmement au début de la fenêtre que dans le cycle normal.
            # Un signal continu n'émet jamais de deuxième ordre. Les sorties
            # projetées pour un front restent privées tant que l'achat est refusé.
            actif = sig.entry[i0:i1].astype(bool)
            fronts = actif & ~np.r_[False, actif[:-1]]
            cycles = []
            for rel in np.flatnonzero(fronts):
                i = i0 + int(rel)
                cycles.extend(simuler(df, sig, regles, i, i+1, atr_v=volatilite,
                                      ouvertes=ouv, compteurs=compteurs, pas_ms=pas_ms))
        else:
            cycles = simuler(df, sig, regles, i0, i1, ouvertes=ouv,
                             compteurs=compteurs if pas_ms is not None else None, pas_ms=pas_ms)
        cand.extend(emballer(c, m) for c in cycles)
        if pas_ms is not None:
            indeterminees[m] = compteurs.get("entrees_indeterminees", 0)
        fin_ouvertes.extend(emballer(o, m) for o in ouv if i0 <= o["signal"] < i1)

    def sans_partiel(c: dict[str, Any]) -> dict[str, Any]:
        m, i = c["marche"], c["signal"]
        s = signaux[m]
        seul = np.zeros(len(s.entry), dtype=bool)
        seul[i] = True
        encore: list[dict[str, Any]] = []
        cycles = simuler(data[m], replace(s, entry=seul), replace(regles, sortie="standard"),
                         i, i+1, ouvertes=encore, pas_ms=pas_ms)
        # L'ordre d'entrée et ses frais n'ont pas changé ; seule la sortie est recalculée.
        [autre] = cycles + encore
        if (autre["entree"], autre["px_entree"], autre["frais_entree"]) != (
                c["entree"], c["px_entree"], c["frais_entree"]):
            raise RuntimeError("entrée différente en recalculant la vente standard")
        return emballer(autre, m)

    rang = {m: k for k, m in enumerate(reversed(marches)
                                      if departage == "inverse" and not partage_egalites else marches)}

    def priorite(e: tuple[int, int, str, dict[str, Any]]) -> tuple[int, int, float, int]:
        t, sens, _, c = e
        m = c["marche"]
        tie = 0
        if partage_egalites:
            # Ordre interne canonique des écritures après décision groupée.
            tie = rang[m]
        elif sens == 1:
            tie = (int.from_bytes(sha256(f"{graine}:{t}:{m}".encode()).digest(), "big")
                   if departage == "aleatoire" else rang[m])
        return t, sens, -c["force"], tie

    # Phases : ventes à l'ouverture de positions antérieures, achats, ventes intrabougie.
    # Les ventes ne sont programmées qu'après la décision d'achat et de taille.
    evenements: list[tuple[tuple[int, int, float, int], int, tuple[int, int, str, dict[str, Any]]]] = []
    sequence = count()

    def planifier(t: int, phase: int, operation: str, c: dict[str, Any]) -> None:
        e = (t, phase, operation, c)
        heappush(evenements, (priorite(e), next(sequence), e))

    for c in cand + fin_ouvertes:
        planifier(c["t_entree"], 1, "achat", c)
    trace = []
    def tracer(c: dict[str, Any], issue: str) -> None:
        if audit_candidats:
            m = c["marche"]
            trace.append({"marche": m, "signal": int(timestamps[m][c["signal"]]),
                          "entree": c["t_entree"], "sortie_proj": c.get("t_sortie"), "issue": issue})
    cycles_incertains = []
    partiels_non_protegeables = 0
    refus_stop_initial = 0
    sorties_sous_minimum = []
    cash = p.capital
    ouvertes: dict[int, dict[str, Any]] = {}
    trades: list[Trade] = []
    refus = {"capital_insuffisant": 0, "minimum_bitvavo": 0, "positions_max": 0, "marche_deja_detenu": 0}
    frais_tot = 0.0
    delta_qte: dict[str, np.ndarray] = {m: np.zeros(len(idx)) for m in marches}
    flux = np.zeros(len(idx))
    ventes_partielles: list[dict[str, Any]] = []
    closes = {m: data[m]["close"].reindex(idx).ffill().to_numpy(float) for m in marches}
    # Préférer l'ouverture à t. Si elle manque, la clôture d'une bougie
    # terminée à t ou avant est observable par convention OHLC ; celle de t
    # est encore future. Ce prix de secours sert au dimensionnement, pas au fill.
    opens = {}
    for m in marches:
        o = data[m]["open"].reindex(idx)
        if pas_ms is None:
            opens[m] = o.ffill().to_numpy(float)
            continue
        connues = data[m]["close"].dropna()
        disponibilite = connues.index.to_numpy(dtype="int64") + pas_ms
        dernier = np.searchsorted(disponibilite, T, side="right") - 1
        secours = np.full(len(T), np.nan)
        present = dernier >= 0
        secours[present] = connues.to_numpy(dtype=float)[dernier[present]]
        opens[m] = o.fillna(pd.Series(secours, index=o.index)).to_numpy(float)

    def valeur_a_ouverture(t: int) -> float:
        k = pos_t[t]
        return cash + sum(x["qte"] * float(np.nan_to_num(opens[x["marche"]][k])) for x in ouvertes.values())

    # Des candidats de force exactement égale et de même heure sont
    # dimensionnés sur un seul état, après les sorties à l'ouverture.
    # S'il manque des places ou un minimum, on ne choisit pas un sous-ensemble
    # sur le nom de marché : on laisse l'ensemble à l'écart, sans réallocation.
    partage: dict[int, float | str] = {}
    if partage_egalites:
        refus.update(egalite_places=0, egalite_budget=0)
    while evenements:
        cle, _, (t, _, operation, c) = heappop(evenements)
        marche = c["marche"]
        k = pos_t[t]
        if operation != "achat":
            x = ouvertes.get(id(c))
            if x is None:
                continue
            if operation == "partiel":
                vente = c["partiel"]
                qte, prix = x["qte_initiale"] * vente["fraction"], vente["prix"]
            else:
                qte, prix = x["qte"], c["px_sortie_reste"]
            notionnel = qte * prix
            if marge_stop is not None and notionnel < p.min_ordre:
                sorties_sous_minimum.append({"marche": marche, "ts": t, "operation": operation,
                                             "notionnel": notionnel})
            f = notionnel * regles.frais
            produit = qte * prix * (1 - regles.frais)
            cash += produit
            flux[k] += produit
            delta_qte[marche][k] -= qte
            frais_tot += f
            x["frais"] += f
            if operation == "partiel":
                x["qte"] -= qte
                x["produit_partiel"] += produit
                ventes_partielles.append({"marche": marche, "ts": t, "qte": qte, "prix": prix,
                                          "frais_eur": f, "produit_eur": produit,
                                          "ouverture": vente["ouverture"] and t > c["t_entree"]})
            else:
                ouvertes.pop(id(c))
                trades.append(Trade(marche, c["t_entree"], t, c["px_entree"], c["px_sortie"], x["qte_initiale"],
                                    x["cout"], x["produit_partiel"] + produit, x["frais"], c["raison"], c["barres"]))
            continue
        if any(o["marche"] == c["marche"] for o in ouvertes.values()):
            refus["marche_deja_detenu"] += 1
            tracer(c, "marche_deja_detenu")
            continue
        if partage_egalites and id(c) not in partage:
            lot = [c]
            detenus = {x["marche"] for x in ouvertes.values()}
            lot.extend(e[3] for key, _, e in evenements
                       if key[:3] == cle[:3] and e[2] == "achat" and e[3]["marche"] not in detenus)
            if len(lot) > 1:
                if len({x["marche"] for x in lot}) != len(lot):
                    raise ValueError("lot ambigu : deux candidats simultanés sur le même marché")
                v0 = valeur_a_ouverture(t)
                expo0 = v0 - cash
                n = len(lot)
                if n > p.max_positions - len(ouvertes):
                    montant_lot: float | str = "egalite_places"
                else:
                    # Chaque débit m donne une valeur à l'ouverture m*r,
                    # avec r connu à l'entrée. v' = v - n*m*(1-r_moyen).
                    ratios = [float(opens[x["marche"]][k]) / (x["px_entree"] * (1 + x["frais_entree"]))
                              for x in lot]
                    r = fsum(ratios) / n
                    den_expo = r + p.exposition_max * (1 - r)
                    den_reserve = 1 - p.reserve * (1 - r)
                    if not (np.isfinite(r) and r > 0 and den_expo > 0 and den_reserve > 0):
                        raise ValueError("valorisation à l'ouverture invalide")
                    budget_individuel = min(v0 * p.fraction_position, cash/n,
                            (cash - v0 * p.reserve) / (n * den_reserve),
                            (v0 * p.exposition_max - expo0) / (n * den_expo))
                    if budget_individuel < max(p.min_ordre * (1 + x["frais_entree"]) for x in lot):
                        montant_lot = "egalite_budget"
                    elif marge_stop is not None and any(
                            x["stop_initial"] <= 0 or
                            budget_individuel * x["stop_initial"] * facteur_sortie <
                            p.min_ordre * (1 + marge_stop) * x["px_entree"] * (1 + x["frais_entree"])
                            for x in lot):
                        montant_lot = "egalite_budget"
                    else:
                        montant_lot = budget_individuel
                partage.update((id(x), montant_lot) for x in lot)
        affecte = partage.pop(id(c), None)
        if isinstance(affecte, str):
            refus[affecte] += 1
            tracer(c, affecte)
            continue
        if len(ouvertes) >= p.max_positions:
            refus["positions_max"] += 1
            tracer(c, "positions_max")
            continue
        v = valeur_a_ouverture(t)
        expo = v - cash
        disponible = cash - v * p.reserve
        montant = (min(v * p.fraction_position, disponible, v * p.exposition_max - expo)
                   if affecte is None else affecte)
        # montant : prélèvement total ; le minimum s'applique au notionnel
        # envoyé avant la commission d'entrée (maker ou taker du cycle).
        minimum_frais_inclus = p.min_ordre * (1 + c["frais_entree"])
        if montant < minimum_frais_inclus:
            raison = "minimum_bitvavo" if disponible >= minimum_frais_inclus else "capital_insuffisant"
            refus[raison] += 1
            tracer(c, raison)
            continue
        qte = montant / (c["px_entree"] * (1 + c["frais_entree"]))
        if marge_stop is not None and (
                c["stop_initial"] <= 0 or qte * c["stop_initial"] * facteur_sortie < p.min_ordre * (1 + marge_stop)):
            refus_stop_initial += 1
            tracer(c, "stop_initial")
            continue
        if regles.sortie == "partiel" and qte * 0.5 * c["px_entree"] * facteur_sortie < p.min_ordre:
            partiels_non_protegeables += 1
            c = sans_partiel(c)
        tracer(c, "achete")
        if c.get("trou_donnees"):
            cycles_incertains.append({"marche": marche, "entree": t, "sortie": c.get("t_sortie")})
        if c["partiel"] is not None:
            t_partiel = c["t_partiel"]
            phase = 0 if c["partiel"]["ouverture"] and t_partiel > t else 2
            planifier(t_partiel, phase, "partiel", c)
        if not c.get("ouverte"):
            t_sortie = c["t_sortie"]
            phase = 0 if c["sortie_ouverture"] and t_sortie > t else 2
            planifier(t_sortie, phase, "solde", c)
        f = montant - qte * c["px_entree"]
        cash -= montant
        frais_tot += f
        ouvertes[id(c)] = {"marche": marche, "qte": qte, "qte_initiale": qte, "cout": montant, "frais": f,
                            "produit_partiel": 0.0, "c": c}
        flux[k] -= montant
        delta_qte[marche][k] += qte
    # Une seule écriture par mouvement réel du laboratoire ; les trades agrégés
    # servent aux statistiques, jamais à créditer les mêmes ventes une seconde fois.
    especes = p.capital + np.cumsum(flux)
    positions = sum((np.cumsum(delta_qte[m]) * np.nan_to_num(closes[m]) for m in marches), np.zeros(len(idx)))
    valeur_serie = especes + positions
    # fin d'étude : positions ouvertes valorisées à la dernière clôture MOINS les coûts de sortie
    latent = sum(x["qte"] * x["c"]["px_valorisation"] * (1 - regles.frais) for x in ouvertes.values())
    final = float(cash + latent)
    # Risque au cours et risque net de liquidation sont deux séries distinctes.
    # Les frais de vente sont imputés aux positions ouvertes seulement ; le
    # cash contient déjà les frais effectivement payés par les cycles soldés.
    facteur_liquidation = (1 - regles.demi_ecart - regles.glissement) * (1 - regles.frais)
    valeur_liquidative = especes + positions * facteur_liquidation

    def baisse_max(serie: np.ndarray) -> float:
        observations = np.concatenate(([p.capital], serie))
        pics = np.maximum.accumulate(observations)
        return float(np.min(observations / pics - 1))

    dd = baisse_max(valeur_serie)
    dd_liquidation = baisse_max(valeur_liquidative)
    t0 = int(debut) if debut is not None else int(T[0])
    t1 = int(fin) if fin is not None else int(T[-1])
    mois = max(0.0, (t1 - t0) / MOIS_MS)
    k0 = int(np.searchsorted(T, t0))
    expo = float(np.mean(positions[k0:] / np.where(valeur_serie[k0:] > 0, valeur_serie[k0:], np.nan))) if k0 < len(T) else 0.0
    return {
        **({"audit_candidats": trace} if audit_candidats else {}),
        **({"horloge": {"entrees_indeterminees": indeterminees, "cycles_avec_trou": cycles_incertains}}
           if pas_ms is not None else {}),
        **({"protection_minimum": {"refus_stop_initial": refus_stop_initial,
                                   "sorties_sous_minimum": sorties_sous_minimum, "marge_stop": marge_stop}}
           if marge_stop is not None else {}),
        "disponible": True, "capital_initial": p.capital, "valeur_finale": final,
        "resultat_eur": final - p.capital, "rendement": final / p.capital - 1, "baisse_max": dd,
        "baisse_max_liquidation": dd_liquidation,
        "frais_eur": frais_tot, "positions_cloturees": len(trades), "positions_ouvertes_fin": len(ouvertes),
        "valeur_latente_fin": latent, "cout_positions_ouvertes_fin": sum(x["cout"] for x in ouvertes.values()),
        "produit_partiel_positions_ouvertes_fin": sum(x["produit_partiel"] for x in ouvertes.values()),
        "frais_positions_ouvertes_fin": sum(x["frais"] for x in ouvertes.values()), "refus": refus, "exposition_moyenne": expo,
        "trades": trades, "ventes_partielles": ventes_partielles,
        "partiels_non_protegeables": partiels_non_protegeables, "especes": pd.Series(especes, index=pd.Index(T)),
        "valeur": pd.Series(valeur_serie, index=pd.Index(T)),
        "valeur_liquidative": pd.Series(valeur_liquidative, index=pd.Index(T)),
        "bilan_economique": {"mois": round(mois, 2), "hebergement_eur": round(mois * HEBERGEMENT_EUR_MOIS, 2),
                             "resultat_trading_eur": final - p.capital,
                             "resultat_apres_hebergement_eur": final - p.capital - round(mois * HEBERGEMENT_EUR_MOIS, 2),
                             "note": "hébergement présenté séparément : il ne fait pas partie de la performance de trading"},
    }

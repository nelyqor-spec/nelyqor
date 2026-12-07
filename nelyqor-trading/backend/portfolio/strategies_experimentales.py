"""PATCH 27 — STRATÉGIES EXPÉRIMENTALES dans le portefeuille fictif principal (simulation uniquement).

Autorisation DISTINCTE de la garde statistique : le propriétaire a autorisé (commande signée, confirmée) des achats
fictifs par des stratégies dont la rentabilité n'est PAS démontrée, pour les observer en conditions réelles. La garde
du moteur principal (20 cycles, t corrigé) n'est ni supprimée ni abaissée : ces achats passent par un chemin séparé,
marqué « expérimental », borné et analysé à part.

Stratégies (définitions EXACTES du laboratoire, réutilisées sans modification : `backend/essai/methodes.py`) :
- ``MS_moyen`` : momentum relatif sélectif 12 h / 24 h / 48 h, seuil 1,0, accord 2, détention ≤ 7 jours, carence 4 h ;
- ``MS_pre``   : hypothèse pré-enregistrée 4 h / 12 h / 24 h, seuil 1,5, accord 2, détention ≤ 24 h ;
même univers que le moteur d'essai (13 marchés, BTC exclu comme facteur), bougies 15 min CLÔTURÉES et REÇUES, décision
dans les 5 minutes suivant la clôture, stop de protection −3·σ·√16 posé à l'entrée et jamais abaissé, sortie quand le
potentiel s'épuise (hystérésis) ou à la durée maximale.
Résultats de référence (laboratoire, 71 marchés, 500 € fictifs par méthode, fournis par le propriétaire) :
MS_moyen −37,86 € ; MS_pre −40,06 € — DÉFICITAIRES. Rien n'est présenté comme rentable ni validé.
Non intégrées ici : V2 (définition introuvable dans le dépôt : jamais inventée) ; MS_court, M1, M2 restent en
observation comparative dans le moteur d'essai isolé ; variantes Rebound du patch 26 en observation (registre).

Bornes (toutes cumulées avec le mode expérimental du patch 25) :
- exposition expérimentale totale ≤ 10 % du capital fictif ; au plus 3 positions expérimentales ;
- montant AUTOMATIQUE selon le risque : perte au stop (frais, écart et glissement compris) = budget de risque de la
  position (0,50 % du capital ; 0,25 % si une position expérimentale corrélée à plus de 0,8 est déjà ouverte), jamais
  plus de 1 % ; plafonnée par le budget restant, 0,5 % du volume échangé sur 24 h ; minimum Bitvavo frais compris ;
- écart achat/vente ≤ 0,40 % ; données 15 min à jour (sinon aucun achat) ; carnet frais (Guardian) ;
- aucun levier ; jamais en réel ; jamais de renforcement ; désactivation immédiate possible.
"""
from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import ROUND_DOWN, Decimal
from typing import Any

import numpy as np
import pandas as pd

from ..core.num import D
from ..essai.methodes import MS_MOYEN, MS_PRE
from ..essai.momentum_selectif import ParamsMS, choix_entree, maintenir, scores

Q_MS = 900_000
FENETRE_DECISION_MS = 5 * 60_000
FACTEUR = "BTC-EUR"
UNIVERS = ("BTC-EUR", "ADA-EUR", "ETH-EUR", "SOL-EUR", "XRP-EUR", "DOGE-EUR", "LTC-EUR", "DOT-EUR", "LINK-EUR",
           "AVAX-EUR", "NEAR-EUR", "BCH-EUR", "TRX-EUR")          # identique à backend/essai/direct.py
METHODE = "stratégie expérimentale (PATCH 27)"
CLE_JOURNAL = "strategies_experimentales_journal"
CLE_SORTIES = "strategies_experimentales_sorties"

# Priorité du propriétaire : MS_moyen puis MS_pre (V2 : définition introuvable, non intégrée)
PRIORITAIRES: dict[str, ParamsMS] = {"MS_moyen": MS_MOYEN, "MS_pre": MS_PRE}
REFERENCES_LABO = {"MS_moyen": -37.86, "MS_pre": -40.06, "MS_court": -95.37, "M1": -300.46, "M2": -318.10}


@dataclass(frozen=True)
class ReglesP27:
    budget_fraction: Decimal = D("0.10")
    positions_max: int = 3
    risque_position: float = 0.005
    risque_correle: float = 0.0025
    risque_max: float = 0.01
    part_volume_max: float = 0.005
    ecart_max: float = 0.004
    correlation_max: float = 0.8
    marches_min_frais: int = 8          # données 15 min à jour sur au moins 8 marchés de l'univers


REGLES = ReglesP27()


def derniere_barre(t_ms: int) -> int | None:
    """Ouverture de la dernière bougie 15 min CLÔTURÉE, si l'on est dans la fenêtre de décision (5 min)."""
    fin = (t_ms // Q_MS) * Q_MS - Q_MS
    return fin if t_ms - (fin + Q_MS) <= FENETRE_DECISION_MS else None


class Flux15m:
    """Bougies 15 min CLÔTURÉES de l'univers MS, avec l'heure de RÉCEPTION (aucune bougie en formation, aucune
    imputation). Relues seulement quand une nouvelle bougie est attendue : ≤ 13 requêtes publiques par quart d'heure."""

    GARDER = 900

    def __init__(self) -> None:
        self.series: dict[str, pd.DataFrame] = {}
        self.maj_ms = 0
        self.erreurs = 0

    def integrer(self, m: str, rows: list[list[Any]], recu_ms: int) -> None:
        if not rows:
            return
        df = pd.DataFrame([[int(r[0]), float(r[4])] for r in rows], columns=["ts", "close"]).set_index("ts")
        df = df[df.index + Q_MS <= recu_ms]                       # bougies clôturées seulement
        df["recu_ms"] = recu_ms
        old = self.series.get(m)
        if old is not None and len(old):
            df = pd.concat([old, df[~df.index.isin(old.index)]])   # une bougie déjà reçue garde sa 1re réception
        self.series[m] = df.sort_index().iloc[-self.GARDER:]

    def a_relire(self, now: int) -> bool:
        return (now // Q_MS) * Q_MS - Q_MS > (self.maj_ms // Q_MS) * Q_MS - Q_MS or not self.series

    async def maj(self, rest: Any, now: int) -> int:
        if not self.a_relire(now):
            return 0
        n = 0
        for m in UNIVERS:
            df = self.series.get(m)
            limite = self.GARDER if df is None or not len(df) else min(self.GARDER, int((now - int(df.index[-1])) // Q_MS) + 2)
            try:
                rows = await rest.candles(m, "15m", limit=max(2, limite))
            except Exception:  # noqa: BLE001 — un marché non relu devient inadmissible (jamais imputé)
                self.erreurs += 1
                continue
            self.integrer(m, rows, now)
            n += 1
        self.maj_ms = now
        return n

    def frais(self, now: int) -> list[str]:
        fin = (now // Q_MS) * Q_MS - Q_MS
        return [m for m, df in self.series.items() if len(df) and int(df.index[-1]) == fin]

    def matrice(self, fin: int, p: ParamsMS) -> tuple[pd.DataFrame, int]:
        """Clôtures T × N alignées sur la grille (trou = NaN), BTC exclu comme dans le laboratoire."""
        idx = np.arange(fin - (p.calib + 1) * Q_MS, fin + 1, Q_MS, dtype="int64")
        c = pd.DataFrame({m: df["close"].reindex(idx) for m, df in sorted(self.series.items())
                          if m != FACTEUR and len(df)}, index=idx)
        return c, len(c) - 1


def signaux(flux: Flux15m, now: int, sorties: Mapping[str, int], ouvertes: Mapping[str, str]) -> list[dict[str, Any]]:
    """Signaux d'entrée des stratégies prioritaires à cet instant (au plus un par stratégie). `sorties` : dernière
    sortie de chaque stratégie (carence) ; `ouvertes` : marché -> stratégie expérimentale déjà en position."""
    fin = derniere_barre(now)
    out: list[dict[str, Any]] = []
    if fin is None:
        return out
    if len(flux.frais(now)) < REGLES.marches_min_frais:
        return [{"refus": f"données 15 min périmées ({len(flux.frais(now))} marchés à jour < "
                          f"{REGLES.marches_min_frais}) : aucun achat expérimental"}]
    for nom, p in PRIORITAIRES.items():
        if nom in ouvertes.values():
            continue                                   # une position au plus par stratégie (comme le laboratoire)
        if now - int(sorties.get(nom, 0)) < p.carence * Q_MS:
            continue
        c, i = flux.matrice(fin, p)
        if i < p.calib - 1 or c.empty:
            continue
        S, A, r24, sig = scores(np.log(c.to_numpy(float)), i, p)
        j = choix_entree(S, A, r24, p)
        if j is None:
            continue
        m = str(c.columns[j])
        if m in ouvertes:
            continue
        out.append({"strategie": nom, "marche": m, "S": float(S[j]), "A": int(A[j]), "sigma_15m": float(sig[j]),
                    "stop_frac": float(1 - math.exp(-p.k_stop * float(sig[j]) * 4.0)), "barre_ms": fin,
                    "detention_max_h": p.detention_max / 4, "horizons_h": [h / 4 for h in p.horizons]})
    return out


def sortie(flux: Flux15m, now: int, strategie: str, marche: str, entree_ms: int) -> str | None:
    """Règle de sortie de la stratégie (le stop natif est géré par le moteur) : durée maximale, puis potentiel épuisé
    (S < seuil de maintien ou accord insuffisant), évalué à la clôture des bougies 15 min seulement."""
    p = PRIORITAIRES.get(strategie)
    if p is None:
        return None
    if now - entree_ms >= p.detention_max * Q_MS:
        return f"{strategie} : durée maximale ({p.detention_max / 4:.0f} h)"
    fin = derniere_barre(now)
    if fin is None or marche not in flux.frais(now):
        return None                                     # données absentes : pas de décision (le stop reste posé)
    c, i = flux.matrice(fin, p)
    if marche not in c.columns or i < p.calib - 1:
        return None
    S, A, _, _ = scores(np.log(c.to_numpy(float)), i, p)
    j = list(c.columns).index(marche)
    if not maintenir(S, A, j, p):
        return f"{strategie} : potentiel épuisé (S = {S[j]:.2f})"
    return None


def correlation_max(flux: Flux15m, marche: str, autres: list[str], barres: int = 672) -> float:
    """Plus forte corrélation des rendements 15 min (7 jours) entre `marche` et les positions expérimentales ouvertes."""
    s = flux.series.get(marche)
    best = 0.0
    if s is None:
        return best
    for o in autres:
        t = flux.series.get(o)
        if t is None or o == marche:
            continue
        a = pd.concat([s["close"], t["close"]], axis=1, join="inner").iloc[-barres:]
        r = np.log(a).diff().dropna()
        if len(r) >= 96:
            best = max(best, float(r.corr().iloc[0, 1]))
    return best


def montant(equity: Decimal, engage: Decimal, positions: int, perte_frac: float, minimum: Decimal,
            volume_24h: Decimal | None, correle: bool) -> tuple[Decimal, str | None, float]:
    """Montant AUTOMATIQUE selon le risque. Renvoie (montant, motif du refus, budget de risque retenu)."""
    r = REGLES
    if positions >= r.positions_max:
        return D(0), f"déjà {positions} positions expérimentales (maximum {r.positions_max})", 0.0
    if not perte_frac > 0:
        return D(0), "perte au stop non calculable", 0.0
    risque = min(r.risque_max, r.risque_correle if correle else r.risque_position)
    m = (equity * D(str(risque)) / D(str(perte_frac))).quantize(D("0.01"), rounding=ROUND_DOWN)
    reste = equity * r.budget_fraction - engage
    if volume_24h is not None and volume_24h > 0:
        m = min(m, (volume_24h * D(str(r.part_volume_max))).quantize(D("0.01"), rounding=ROUND_DOWN))
    m = min(m, reste.quantize(D("0.01"), rounding=ROUND_DOWN))
    if m < minimum:
        return D(0), (f"budget expérimental insuffisant : {m:.2f} € possible < minimum {minimum:.2f} € "
                      f"({engage:.2f} € déjà engagés sur {equity * r.budget_fraction:.2f} €)"), risque
    if float(m) * perte_frac > float(equity) * r.risque_max + 1e-9:
        return D(0), "perte au stop supérieure à 1 % du capital fictif", risque
    return m, None, risque


def invariants(d: dict[str, Any]) -> str | None:
    """Invariants revérifiés juste avant la soumission (garde-fou final)."""
    e = d.get("experimental") or {}
    if e.get("autorisation") != "proprietaire":
        return "achat expérimental sans autorisation du propriétaire"
    if e.get("strategie") not in PRIORITAIRES:
        return "stratégie expérimentale non autorisée aux achats"
    stop, ref = d.get("stop"), d.get("prix_reference_achat")
    if stop is None or ref is None or not 0 < float(stop) < float(ref):
        return "stop non situé sous le prix d'entrée"
    pe, bp = d.get("perte_estimee_au_stop_eur"), d.get("budget_perte_eur")
    if pe is None or bp is None or float(pe) > float(bp) + 1e-9:
        return f"perte au stop {pe} € > budget {bp} €"
    return None


def registre(journal: list[dict[str, Any]], cycles: list[dict[str, Any]]) -> dict[str, Any]:
    """Registre analytique PAR STRATÉGIE expérimentale (résultats réels de la simulation, après frais, jamais
    extrapolés) : achats, ventes, gains, pertes, taux de réussite, résultat net, perte maximale cumulée."""
    from . import experimental as EX

    b = EX.bilan(journal, cycles)
    out: dict[str, Any] = {}
    for nom in PRIORITAIRES:
        lignes = [x for x in b["lignes"] if x.get("strategie") == nom]
        closes = [x for x in lignes if x["statut"] == "clôturée"]
        res = [float(x["resultat_net_eur"] or 0.0) for x in sorted(closes, key=lambda x: x.get("ts") or 0)]
        cumul, pic, dd = 0.0, 0.0, 0.0
        for r in res:
            cumul += r
            pic = max(pic, cumul)
            dd = min(dd, cumul - pic)
        out[nom] = {"achats": len(lignes), "ventes": len(closes), "ouvertes": sum(x["statut"] == "ouverte" for x in lignes),
                    "gagnantes": sum(r > 0 for r in res), "perdantes": sum(r <= 0 for r in res),
                    "taux_reussite": round(sum(r > 0 for r in res) / len(res), 4) if res else None,
                    "gains_eur": round(sum(r for r in res if r > 0), 2), "pertes_eur": round(sum(r for r in res if r <= 0), 2),
                    "resultat_net_eur": round(sum(res), 2), "perte_max_cumulee_eur": round(dd, 2),
                    "frais_eur": round(sum(float(x["frais_eur"] or 0) for x in closes), 2),
                    "reference_laboratoire_eur": REFERENCES_LABO.get(nom),
                    "statut": "expérimental (non validé)",
                    "conclusion": ("trop peu de positions clôturées pour conclure (moins de 30)" if len(res) < 30 else
                                   "première lecture possible ; à confirmer avant toute adoption")}
    return out

"""PATCH 15 (contre-expertise) — intégration des horizons dans le moteur, en OBSERVATION (aucun impact financier).

À chaque nouvelle bougie horaire, après la gestion des positions et les décisions (priorités préservées) :
1. la chaîne de décision en 12 étapes (backend/portfolio/chaine.py) est exécutée sur un nombre BORNÉ de marchés, avec
   les bougies 15 min, 1 h et 1 j réellement disponibles (contexte hebdomadaire et mensuel agrégé du journalier) ;
2. chaque configuration présente est enregistrée comme « opportunité observée », qu'elle soit refusée ou non ;
3. plus tard, quand assez de bougies sont connues, son issue est mesurée avec les MÊMES règles de cycle complet
   (cycle.simuler) que le moteur et le laboratoire ; l'apprentissage agrégé (par stratégie et régime) est conservé
   durablement (clé-valeur du moteur : survit aux redémarrages et mises à jour).
Une proposition d'achat n'est transmise à l'exécution que pour une stratégie AUTORISÉE (liste vide par défaut) ; sinon
rien n'est acheté. L'apprentissage est une INFORMATION : il ne modifie jamais une stratégie ni un seuil.
"""
from __future__ import annotations

import time
from typing import Any

import numpy as np
import pandas as pd

from ..strategies.base import Signals
from ..strategies.cycle import simuler
from ..strategies.horizons import HORIZONS, STRATEGIES_AUTORISEES, Horizon, atr_de
from . import chaine

MAX_OBSERVEES = 3000
MAX_MARCHES = 12
BUDGET_S = 2.0


def contexte_long(d1: pd.DataFrame | None) -> dict[str, Any]:
    """Tendance hebdomadaire et mensuelle (agrégées causalement du journalier) : contexte, jamais déclencheur."""
    if d1 is None or len(d1) < 60:
        return {"disponible": False}
    s = pd.Series(d1["close"].to_numpy(float), index=pd.to_datetime(d1.index, unit="ms", utc=True))
    out: dict[str, Any] = {"disponible": True}
    for nom, regle, n in (("hebdomadaire", "W", 10), ("mensuel", "MS", 6)):
        x = s.resample(regle).last().dropna().iloc[:-1]     # dernière période INCOMPLÈTE exclue
        out[nom] = None if len(x) < n + 1 else ("hausse" if x.iloc[-1] > x.iloc[-n:].mean() else "baisse")
    return out


def enregistrer(etat: dict[str, Any], marche: str, resultat: dict[str, Any], horizons: dict[str, Horizon],
                donnees: dict[str, pd.DataFrame], now_ms: int) -> int:
    """Ajoute les configurations présentes (étape 4) au journal des opportunités observées. Renvoie le nombre ajouté."""
    obs = etat.setdefault("observees", [])
    cfgs = next((e for e in resultat.get("etapes", []) if e.get("etape") == 4), None)
    if not cfgs or cfgs.get("statut") != "ok":
        return 0
    noms = [x.strip() for x in str(cfgs.get("detail", "")).split(",") if x.strip()]
    reg = next((e.get("detail") for e in resultat.get("etapes", []) if e.get("etape") == 2), None)
    n = 0
    for k, h in horizons.items():
        df = donnees.get(h.unite)
        if df is None or not len(df):
            continue
        for s in h.strategies:
            if s not in noms:
                continue
            ts = int(df.index[-1])
            if any(o["strategie"] == s and o["marche"] == marche and o["ts_signal"] == ts for o in obs):
                continue
            obs.append({"marche": marche, "horizon": k, "strategie": s, "unite": h.unite, "ts_signal": ts,
                        "prix_signal": float(df["close"].iloc[-1]), "conclusion": resultat.get("conclusion"),
                        "regime": reg, "achete": bool(resultat.get("achat")), "issue": None, "ts_obs": now_ms})
            n += 1
    etat["observees"] = obs[-MAX_OBSERVEES:]
    return n


def evaluer_issues(etat: dict[str, Any], marche: str, donnees: dict[str, pd.DataFrame],
                   horizons: dict[str, Horizon] = HORIZONS) -> int:
    """Issue NETTE (cycle complet, mêmes règles) des opportunités observées dont la position fictive est terminée."""
    appr = etat.setdefault("apprentissage", {})
    n = 0
    for o in etat.get("observees", []):
        if o["marche"] != marche or o.get("issue") is not None:
            continue
        h = horizons.get(o["horizon"])
        df = donnees.get(o["unite"])
        if h is None or df is None or o["strategie"] not in h.strategies:
            continue
        idx = np.flatnonzero(df.index.to_numpy(dtype="int64") == o["ts_signal"])
        if not len(idx):
            continue
        i = int(idx[0])
        base = h.strategies[o["strategie"]](df)
        seul = np.zeros(len(df), bool)
        seul[i] = True
        cyc = simuler(df, Signals(seul, base.exit, base.strength, base.max_bars), h.regles, i, i + 1, atr_de(df))
        if not cyc:
            continue                                         # position fictive encore ouverte : plus tard
        c = cyc[0]
        o["issue"] = {"net": c["net"], "brut": c["brut"], "raison": c["raison"], "barres": c["barres"]}
        cle = f"{o['strategie']}|{o.get('regime') or 'inconnu'}"
        a = appr.setdefault(cle, {"n": 0, "somme": 0.0, "somme_carres": 0.0, "gagnantes": 0, "refusees": 0,
                                  "gagnantes_sans_frais": 0})
        a["n"] += 1
        a["somme"] += c["net"]
        a["somme_carres"] += c["net"] ** 2
        a["gagnantes"] += int(c["net"] > 0)
        a["gagnantes_sans_frais"] += int(c["brut"] > 0)
        a["refusees"] += int(not o.get("achete"))
        n += 1
    return n


def synthese(etat: dict[str, Any]) -> list[dict[str, Any]]:
    """Apprentissage agrégé lisible (onglet IA) : jamais présenté comme une stratégie validée."""
    out = []
    for cle, a in sorted(etat.get("apprentissage", {}).items()):
        s, reg = cle.split("|", 1)
        m = a["somme"] / a["n"] if a["n"] else None
        sd = (max(0.0, a["somme_carres"] / a["n"] - m * m) ** 0.5) if a["n"] > 1 and m is not None else None
        out.append({"strategie": s, "regime": reg, "observations": a["n"], "esperance_nette": m,
                    "erreur_type": sd / a["n"] ** 0.5 if sd is not None else None,
                    "part_gagnante": a["gagnantes"] / a["n"] if a["n"] else None,
                    "part_gagnante_sans_frais": a["gagnantes_sans_frais"] / a["n"] if a["n"] else None,
                    "statut": "observation (aucun capital engagé)"})
    return out


class ObservateurHorizons:
    """Orchestration bornée (marchés, temps, requêtes) : appelée par le moteur après les décisions."""

    def __init__(self, limites: Any, autorisees: frozenset[str] = STRATEGIES_AUTORISEES,
                 horizons: dict[str, Horizon] | None = None) -> None:
        self.limites = limites
        self.autorisees = autorisees
        self.horizons = horizons or HORIZONS
        self.cache: dict[tuple[str, str], tuple[int, pd.DataFrame]] = {}
        self.derniere_heure = -1

    def donnees(self, marche: str, d1h: pd.DataFrame | None) -> dict[str, pd.DataFrame]:
        out: dict[str, pd.DataFrame] = {}
        if d1h is not None:
            out["1h"] = d1h
        for iv in ("15m", "1d"):
            c = self.cache.get((marche, iv))
            if c is not None:
                out[iv] = c[1]
        return out

    def a_rafraichir(self, marches: list[str], now_ms: int) -> list[tuple[str, str]]:
        """Bougies 15 min (toutes les 15 min, 10 marchés au plus) et 1 j (une fois par jour) à télécharger."""
        out = []
        for k, m in enumerate(marches[:MAX_MARCHES]):
            for iv, age, lim in (("15m", 900_000, 10), ("1d", 86_400_000, MAX_MARCHES)):
                if k >= lim:
                    continue
                c = self.cache.get((m, iv))
                if c is None or now_ms - c[0] >= age:
                    out.append((m, iv))
        return out

    def mettre_en_cache(self, marche: str, iv: str, lignes: list[list[Any]], now_ms: int) -> None:
        pas = {"15m": 900_000, "1d": 86_400_000}[iv]
        u = {int(r[0]): [float(x) for x in r[1:6]] for r in lignes if int(r[0]) + pas <= now_ms}  # clôturées seulement
        if not u:
            return
        ts = sorted(u)
        df = pd.DataFrame([u[t] for t in ts], columns=["open", "high", "low", "close", "volume"],
                          index=pd.Index(ts, dtype="int64"))
        self.cache[(marche, iv)] = (now_ms, df)

    def observer(self, etat: dict[str, Any], marches: list[str], bougies_1h: dict[str, pd.DataFrame],
                 spreads: dict[str, float | None], volumes: dict[str, float | None], now_ms: int) -> dict[str, Any]:
        heure = now_ms // 3_600_000
        if heure == self.derniere_heure:
            return {"execute": False}
        self.derniere_heure = heure
        t0 = time.monotonic()
        res: dict[str, Any] = {}
        propositions = []
        for m in marches[:MAX_MARCHES]:
            if time.monotonic() - t0 > BUDGET_S:
                res[m] = {"conclusion": "non analysé : budget de temps du cycle atteint (priorité aux positions)"}
                continue
            d = self.donnees(m, bougies_1h.get(m))
            r = chaine.evaluer(m, d, spreads.get(m), volumes.get(m), now_ms, self.limites, self.autorisees,
                               self.horizons)
            r["contexte_long"] = contexte_long(d.get("1d"))
            enregistrer(etat, m, r, self.horizons, d, now_ms)
            evaluer_issues(etat, m, d, self.horizons)
            res[m] = {"conclusion": r["conclusion"], "etapes": r["etapes"], "contexte_long": r["contexte_long"],
                      "candidat": r.get("candidat")}
            if r.get("achat"):
                propositions.append(r)
        etat["derniere_analyse"] = {"ts": now_ms, "marches": res, "duree_s": round(time.monotonic() - t0, 3)}
        return {"execute": True, "propositions": propositions, "resultats": res}


def sortie_horizon(h: Horizon, nom: str, df: pd.DataFrame | None, entree_ms: int) -> tuple[str, str] | None:
    """Sortie d'une position ouverte par une stratégie d'horizon, avec les règles du cycle (`cycle.simuler`) :
    invalidation après la durée minimale, durée maximale — comptées en bougies de l'UNITÉ de l'horizon. Le stop est
    tenu par l'ordre de protection de l'échange et par la vérification du prix du moteur. None : conserver."""
    if df is None or nom not in h.strategies or not len(df):
        return None
    sig = h.strategies[nom](df)
    tenue = int((df.index.to_numpy(dtype="int64") >= entree_ms // h.ms_barre * h.ms_barre).sum())
    if tenue >= h.regles.min_hold and h.regles.sortie != "sans_invalidation" and bool(sig.exit[-1]):
        return "vendre", f"invalidation de la thèse ({h.nom}, {nom})"
    if tenue >= sig.max_bars:
        return "vendre", f"durée maximale de la stratégie ({sig.max_bars} bougies {h.unite})"
    return None

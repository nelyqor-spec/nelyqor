#!/usr/bin/env python3
"""PATCH 25 — INTELLIGENCE DES ACHATS : étude de LABORATOIRE sur bougies RÉELLES publiques de Bitvavo.

Rien n'est activé : aucune clé, aucun ordre, aucune base de production. Les règles et seuils sont PRÉ-ENREGISTRÉS
ci-dessous (constantes), fixés avant toute mesure ; aucun n'est ajusté sur les résultats.

Questions :
A. La garde statistique du moteur rend-elle les achats excessivement rares ? Combien de signaux passent chaque
   condition (250 bougies, 20 cycles, espérance > 0, t ≥ seuil corrigé), et que valaient ceux qui ont été refusés ?
B. Des alternatives exploitant un historique plus limité font-elles MIEUX après frais, hors échantillon ?
   - G0  « actuelle »            : n ≥ 20, espérance > 0, t ≥ max(2, Bonferroni sur 6 × 165 hypothèses) ;
   - G0b « actuelle, univers »   : idem, Bonferroni sur 6 × marchés de l'étude ;
   - G1  « Bonferroni actifs »   : idem, Bonferroni sur le nombre de signaux RÉELLEMENT présents à cette heure ;
   - G2  « bayes mutualisé »     : modèle hiérarchique, loi commune sur tous les autres marchés (plancher prudent
                                    τ² = σ²/50), borne basse a posteriori > 0 avec z ≈ 2,13 ;
   - G2b « bayes mutualisé 200 » : idem, plancher τ² = σ²/200 (mutualisation plus forte) ;
   - G3  « bayes par classe »    : loi commune limitée aux marchés de la même classe de volatilité ;
   - EXP « expérimental »        : probabilité a posteriori d'une espérance positive ≥ 80 % (z = 0,84, plancher 50),
                                    pour le mode expérimental à petites positions ;
   - TOUS : tous les signaux (aucune garde) — référence, PAS une proposition.
C. Gestion du risque : les quatre anciens profils et la gestion automatique, sur un portefeuille fictif de 500 € et
   les MÊMES signaux acceptés (montants, bornes immuables, minimum de 5 €, perte de stress).
D. Hausses sans déclenchement : parmi les hausses horaires nettes de frais (≥ 3 % en 3 h), combien ont été précédées
   ou accompagnées d'un signal des six stratégies ? Et des trois règles de détection précoce (15 min, multi-horizons) ?
E. Détection précoce : les trois règles du laboratoire (15 min), même protocole de garde et de résultat.

Protocole : chaque décision n'utilise que des cycles TERMINÉS avant elle (fenêtre glissante de 3000 h comme le
moteur). Période « historique » = 70 % les plus anciens ; période « inédite » = 30 % les plus récents (rien n'y a été
réglé). Les résultats sont des rendements NETS (frais taker 0,25 % par ordre, demi-écart et glissement déduits).

  python scripts/etude_patch25.py --markets BTC-EUR,ETH-EUR --out ../etude_patch25.json
"""
from __future__ import annotations

import argparse
import json
import os
import resource
import sys
import time
from decimal import Decimal
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

from backend.core.config import HardLimits, load_strategy_params  # noqa: E402
from backend.models.regime import Regime, classify_regime  # noqa: E402
from backend.portfolio import garde_bayes as GB  # noqa: E402
from backend.portfolio import risque_auto as RA  # noqa: E402
from backend.portfolio.decision import budget_risque_arrondi, choose_fraction  # noqa: E402
from backend.portfolio.profils import PROFILS  # noqa: E402
from backend.portfolio.risk import RiskInputs, normalize_volatility, position_cap, risk_score  # noqa: E402
from backend.strategies.base import build_strategies  # noqa: E402
from backend.strategies.cycle import Regles, seuil_tests_multiples, simuler  # noqa: E402
from backend.strategies.detection_precoce import STRATEGIES_PRECOCES  # noqa: E402

H, Q = 3_600_000, 900_000
FENETRE_BARRES = 3000                 # historique du moteur (≈ 125 jours en 1 h)
PART_HISTORIQUE = 0.70
MARCHES_PRODUCTION = 165              # marchés éligibles et analysés en production (constat du 7 décembre)
N_STRATEGIES = 6
CAPITAL = Decimal("500")
MIN_ORDRE = Decimal("5")
HAUSSE_MIN, HAUSSE_BARRES = 0.03, 3
GARDES = ("G0", "G0b", "G1", "G2", "G2b", "G3", "EXP", "TOUS")
REGLES_BAYES = {"G2": GB.ReglesBayes(), "G2b": GB.ReglesBayes(n_equiv_max=200.0),
                "G3": GB.ReglesBayes(marches_min=3), "EXP": GB.ReglesBayes(z=0.8416)}
METHODES = ("prudent", "equilibre", "dynamique", "agressif", "automatique")


def charger(root: str, markets: list[str], unite: str, minimum: int) -> dict[str, pd.DataFrame]:
    from backend.data.store import CandleStore
    st = CandleStore(root)
    out = {}
    for m in markets:
        try:
            df = st.load_real(m, unite)
        except Exception:  # noqa: BLE001,S112 — marché absent : visible dans la couverture
            continue
        if len(df) >= minimum:
            out[m] = df[~df.index.duplicated(keep="last")].sort_index()
    return out


def vol_jour(c: np.ndarray, i: int, barres_jour: int) -> float:
    x = np.diff(np.log(c[max(0, i - 14 * barres_jour):i + 1]))
    return float(np.nanstd(x) * np.sqrt(barres_jour)) if len(x) > 5 else float("nan")


# ------------------------------------------------------------------------------------------- candidats et cycles
def candidats(data: dict[str, pd.DataFrame], strategies: list[Any], barres_jour: int) -> tuple[list[dict[str, Any]],
                                                                                               dict[int, int]]:
    """Tous les cycles simulés (un par signal pris, renouvellement compris) avec le contexte connu au signal."""
    out: list[dict[str, Any]] = []
    actifs: dict[int, int] = {}
    regles = Regles()
    for mk, df in data.items():
        ts = np.asarray(df.index, dtype="int64")
        c = df["close"].to_numpy(float)
        reg = classify_regime(df)
        for s in strategies:
            sig = s.signals(df)
            for t in ts[sig.entry]:
                actifs[int(t)] = actifs.get(int(t), 0) + 1
            for cy in simuler(df, sig, regles):
                i = int(cy["signal"])
                if i < 250:                       # le moteur exige 250 bougies d'historique
                    continue
                out.append({"marche": mk, "strategie": s.name, "i": i, "ts": int(ts[i]), "ts_entree": int(ts[cy["entree"]]),
                            "ts_sortie": int(ts[min(cy["sortie"], len(ts) - 1)]), "net": float(cy["net"]),
                            "brut": float(cy["brut"]), "barres": int(cy["barres"]), "raison": cy["raison"],
                            "force": float(np.clip(sig.strength[i], 0, 1)), "vol_jour": vol_jour(c, i, barres_jour),
                            "baissier": reg[i] == Regime.BEARISH.value, "volatil": reg[i] == Regime.VOLATILE.value})
    out.sort(key=lambda x: x["ts"])
    return out, actifs


def classes_volatilite(cands: list[dict[str, Any]]) -> None:
    """Classe de volatilité (terciles des volatilités journalières observées au même moment, causal par jour)."""
    v = np.array([x["vol_jour"] for x in cands], dtype=float)
    q1, q2 = np.nanquantile(v, [1 / 3, 2 / 3]) if np.isfinite(v).any() else (0, 0)
    for x in cands:
        vj = x["vol_jour"]
        x["classe"] = 0 if not vj == vj or vj <= q1 else 1 if vj <= q2 else 2


# ------------------------------------------------------------------------------------------- gardes
class Index:
    """Cycles terminés par stratégie, triés par date de sortie : statistiques par marché en O(log n)."""

    def __init__(self, cands: list[dict[str, Any]], marches: list[str]) -> None:
        self.mi = {m: k for k, m in enumerate(marches)}
        self.par: dict[str, dict[str, np.ndarray]] = {}
        for s in {x["strategie"] for x in cands}:
            xs = sorted((x for x in cands if x["strategie"] == s), key=lambda x: x["ts_sortie"])
            self.par[s] = {"sortie": np.array([x["ts_sortie"] for x in xs], dtype="int64"),
                           "entree": np.array([x["ts_entree"] for x in xs], dtype="int64"),
                           "m": np.array([self.mi[x["marche"]] for x in xs], dtype=int),
                           "classe": np.array([x.get("classe", 0) for x in xs], dtype=int),
                           "net": np.array([x["net"] for x in xs], dtype=float)}

    def fenetre(self, s: str, t: int, pas: int) -> dict[str, np.ndarray]:
        d = self.par[s]
        j = int(np.searchsorted(d["sortie"], t, side="left"))          # sorties STRICTEMENT avant la décision
        k = d["entree"][:j] >= t - FENETRE_BARRES * pas
        return {key: v[:j][k] for key, v in d.items()}

    def stats(self, w: dict[str, np.ndarray], filtre: np.ndarray | None = None) -> tuple[np.ndarray, ...]:
        m, x = w["m"], w["net"]
        if filtre is not None:
            m, x = m[filtre], x[filtre]
        nm = len(self.mi)
        n = np.bincount(m, minlength=nm).astype(float)
        s1 = np.bincount(m, weights=x, minlength=nm)
        s2 = np.bincount(m, weights=x * x, minlength=nm)
        with np.errstate(invalid="ignore", divide="ignore"):
            moy = np.where(n > 0, s1 / np.maximum(n, 1), 0.0)
        ss = np.maximum(0.0, s2 - n * moy * moy)
        return n, moy, ss


def garde_t(net: np.ndarray, k: float) -> tuple[bool, str, float | None]:
    n = len(net)
    if n < 20:
        return False, "moins de 20 cycles", None
    m = float(net.mean())
    se = float(net.std(ddof=1)) / np.sqrt(n)
    t = m / se if se > 0 else 0.0
    if m <= 0:
        return False, "espérance nette ≤ 0", t
    if t < k:
        return False, "t sous le seuil", t
    return True, "accepté", t


def evaluer_gardes(cands: list[dict[str, Any]], idx: Index, actifs: dict[int, int], pas: int, n_marches: int) -> None:
    k0 = max(2.0, seuil_tests_multiples(N_STRATEGIES * MARCHES_PRODUCTION))
    k0b = max(2.0, seuil_tests_multiples(N_STRATEGIES * n_marches))
    for x in cands:
        w = idx.fenetre(x["strategie"], x["ts"], pas)
        mi = idx.mi[x["marche"]]
        propre = w["net"][w["m"] == mi]
        x["n_hist"] = int(len(propre))
        x["moy_hist"] = float(propre.mean()) if len(propre) else None
        x["sd_hist"] = float(propre.std(ddof=1)) if len(propre) > 1 else None
        g: dict[str, bool] = {}
        motif: dict[str, str] = {}
        g["G0"], motif["G0"], x["t_hist"] = garde_t(propre, k0)
        g["G0b"], motif["G0b"], _ = garde_t(propre, k0b)
        g["G1"], motif["G1"], _ = garde_t(propre, max(2.0, seuil_tests_multiples(max(1, actifs.get(x["ts"], 1)))))
        n, moy, ss = idx.stats(w)
        for nom in ("G2", "G2b", "EXP"):
            r = REGLES_BAYES[nom]
            loi = GB.loi_commune_stats(np.delete(n, mi), np.delete(moy, mi), np.delete(ss, mi), r.n_equiv_max)
            ok, mo, post = _bayes(loi, propre, r)
            g[nom], motif[nom] = ok, mo
            if nom == "G2":
                x["post_G2"] = post
            if nom == "EXP":
                x["post_EXP"] = post
        r = REGLES_BAYES["G3"]
        nc, moyc, ssc = idx.stats(w, (w["classe"] == x["classe"]) & (w["m"] != mi))
        loi = GB.loi_commune_stats(nc, moyc, ssc, r.n_equiv_max)
        g["G3"], motif["G3"], _ = _bayes(loi, propre, r)
        g["TOUS"], motif["TOUS"] = True, "aucune garde"
        x["gardes"], x["motifs"] = g, motif
        x["pool"] = w["net"][w["m"] != mi][-300:]          # scénarios mutualisés récents (dimensionnement bayésien)


def _bayes(loi: dict[str, Any] | None, propre: np.ndarray, r: GB.ReglesBayes) -> tuple[bool, str, dict[str, float] | None]:
    if loi is None or loi["n_total"] < r.n_min_total or loi["marches"] < r.marches_min:
        return False, "loi commune insuffisante", None
    post = GB.a_posteriori(propre, loi)
    if post["moyenne"] - r.z * post["ecart_type"] <= 0:
        return False, "espérance a posteriori non démontrée", post
    return True, "accepté", post


# ------------------------------------------------------------------------------------------- résultats
def resume(xs: list[dict[str, Any]]) -> dict[str, Any]:
    net = np.array([x["net"] for x in xs], dtype=float)
    n = len(net)
    if not n:
        return {"n": 0}
    se = float(net.std(ddof=1)) / np.sqrt(n) if n > 1 else float("nan")
    return {"n": n, "faux_signaux": int((net < 0).sum()), "part_gagnante": round(float((net > 0).mean()), 4),
            "moyenne_nette": round(float(net.mean()), 5), "mediane_nette": round(float(np.median(net)), 5),
            "somme_nette": round(float(net.sum()), 4), "t": round(float(net.mean()) / se, 3) if se == se and se > 0 else None,
            "pire": round(float(net.min()), 4), "meilleur": round(float(net.max()), 4),
            "brut_moyen": round(float(np.mean([x["brut"] for x in xs])), 5),
            "duree_mediane_barres": float(np.median([x["barres"] for x in xs]))}


def entonnoir(xs: list[dict[str, Any]]) -> dict[str, Any]:
    """Où les signaux s'arrêtent dans la garde actuelle (G0), et ce que valaient ceux arrêtés à chaque étape."""
    out: dict[str, Any] = {"signaux": len(xs)}
    for mo in ("moins de 20 cycles", "espérance nette ≤ 0", "t sous le seuil", "accepté"):
        sel = [x for x in xs if x["motifs"]["G0"] == mo]
        out[mo] = resume(sel)
    return out


# ------------------------------------------------------------------------------------------- portefeuille fictif
def dimensionner(x: dict[str, Any], methode: str, garde: str, equity: Decimal, limits: HardLimits) -> tuple[Decimal, str]:
    """Montant d'une entrée pour une méthode (ancien profil ou automatique). Reprend les formules du moteur
    (risk_score, position_cap, choose_fraction, budget de l'arrondi, perte de stress), sur ce que l'étude connaît."""
    propre = np.asarray(x["_propre"], dtype=float)
    post = x.get("post_EXP" if garde == "EXP" else "post_G2")
    if len(propre) >= 20 and garde not in ("G2", "G2b", "G3", "EXP"):
        scen = propre
        mean = float(propre.mean())
        se = float(propre.std(ddof=1)) / np.sqrt(len(propre))
        t = x.get("t_hist")
    else:                                             # garde mutualisée : scénarios mutualisés recentrés a posteriori
        if post is None or len(x["pool"]) < 20:
            return Decimal(0), "scénarios insuffisants"
        scen = np.asarray(x["pool"], dtype=float)
        scen = scen - scen.mean() + post["moyenne"]
        mean, se = post["moyenne"], post["ecart_type"]
        t = mean / se if se > 0 else None
    unc = float(np.clip(se / max(abs(mean), 1e-4), 0, 1))
    vj = x["vol_jour"] if x["vol_jour"] == x["vol_jour"] else 0.05
    rs = risk_score(RiskInputs(volatility=normalize_volatility(vj), liquidity=0.2,
                               bearish=1.0 if x["baissier"] else 0.5 if x["volatil"] else 0.0, anomaly=0.0,
                               uncertainty=unc))
    conf = float(100 * x["force"] * (1 - unc * 0.5))
    rt = 2 * (0.0025 + 0.0005 + 0.001)
    echelle = 1.0
    if methode == "automatique":
        ev = RA.Evaluation(risque=rs, t=t, seuil_t=x["_k"], esperance_nette=mean, cout_aller_retour=rt)
        prof = RA.profil_pour(ev)
        echelle = RA.facteur_rendement(ev)
    else:
        prof = PROFILS[methode]
        if prof.refuse_baissier and x["baissier"]:
            return Decimal(0), "profil : régime baissier"
        if rs > prof.risque_max:
            return Decimal(0), "profil : risque trop élevé"
        if t is not None and garde in ("G0", "G0b", "G1") and t < prof.incertitude_k:
            return Decimal(0), "profil : t sous son k"
    cap = position_cap(equity, rs, conf, base_fraction=prof.plafond_base)
    cap_frac = float(cap / equity) if equity > 0 else 0.0
    ch = choose_fraction(scen, cap_frac, lam=prof.lambda_cvar, gamma=prof.gamma_incertitude, uncertainty=unc,
                         kelly_fraction=prof.kelly_fraction)
    f = ch["f"] * echelle
    if prof.t_min_reduit is not None and f <= 0 and ch["mean_shrunk"] > 0 and ch["f_kelly"] > 0:
        f = 0.5 * min(ch["f_kelly"], cap_frac) * echelle
    montant = (equity * Decimal(str(round(f, 6)))).quantize(Decimal("0.01"))
    stress = Decimal(str(min(0.5, 3 * vj / np.sqrt(24) + 0.1)))
    max_stress = equity * prof.perte_stress_max
    if montant * stress > max_stress:
        montant = (max_stress / stress).quantize(Decimal("0.01"))
    montant = min(montant, equity * limits.max_position_fraction, limits.max_order_eur)
    if montant < MIN_ORDRE:
        if prof.arrondi_minimum and montant >= MIN_ORDRE / 2:
            budget = budget_risque_arrondi(scen, equity, cap, lam=prof.lambda_cvar, gamma=prof.gamma_incertitude,
                                           uncertainty=unc)
            if budget >= MIN_ORDRE:
                return MIN_ORDRE, "arrondi au minimum (budget de risque suffisant)"
        return Decimal(0), "sous le minimum de 5 €"
    return montant, "ok"


def portefeuille(cands: list[dict[str, Any]], garde: str, methode: str, limits: HardLimits,
                 depuis: int | None = None, jusqu: int | None = None) -> dict[str, Any]:
    """Portefeuille fictif de 500 € : entrées acceptées dans l'ordre chronologique, sorties à leur date de sortie,
    une position par marché, bornes immuables (position 35 %, exposition 90 %, réserve 10 %, minimum 5 €)."""
    evts = [x for x in cands if x["gardes"][garde] and (depuis is None or x["ts"] >= depuis)
            and (jusqu is None or x["ts"] < jusqu)]
    cash, equity_real = CAPITAL, CAPITAL
    ouvertes: list[tuple[int, str, Decimal, float]] = []
    courbe = [float(CAPITAL)]
    pris, refus = 0, {}
    for x in evts:
        for o in sorted([o for o in ouvertes if o[0] <= x["ts_entree"]]):
            ouvertes.remove(o)
            gain = o[2] * Decimal(str(o[3]))
            cash += o[2] + gain
            equity_real += gain
            courbe.append(float(equity_real))
        if any(o[1] == x["marche"] for o in ouvertes):
            refus["position déjà ouverte sur ce marché"] = refus.get("position déjà ouverte sur ce marché", 0) + 1
            continue
        montant, motif = dimensionner(x, methode, garde, equity_real, limits)
        expo = sum((o[2] for o in ouvertes), Decimal(0))
        libre = min(cash - equity_real * limits.min_reserve_fraction,
                    equity_real * limits.max_total_exposure_fraction - expo)
        if montant > 0 and montant > libre:
            montant = libre.quantize(Decimal("0.01")) if libre >= MIN_ORDRE else Decimal(0)
            motif = "trésorerie ou exposition" if montant == 0 else motif
        if montant <= 0:
            refus[motif] = refus.get(motif, 0) + 1
            continue
        cash -= montant
        ouvertes.append((x["ts_sortie"], x["marche"], montant, x["net"]))
        pris += 1
    for o in sorted(ouvertes):
        gain = o[2] * Decimal(str(o[3]))
        equity_real += gain
        courbe.append(float(equity_real))
    c = np.array(courbe)
    dd = float(np.max(1 - c / np.maximum.accumulate(c))) if len(c) > 1 else 0.0
    return {"transactions": pris, "capital_final": round(float(equity_real), 2),
            "rendement": round(float(equity_real / CAPITAL - 1), 5), "perte_maximale": round(dd, 5),
            "refus_dimensionnement": refus}


# ------------------------------------------------------------------------------------------- hausses manquées
def hausses(data: dict[str, pd.DataFrame], signaux: dict[str, dict[str, np.ndarray]], pas: int,
            n_barres: int) -> dict[str, Any]:
    """Hausses nettes de frais (≥ 3 % en 3 h) et part précédée / accompagnée d'un signal (fenêtre : 1 h avant le
    début jusqu'au début)."""
    cout = 2 * (0.0025 + 0.0005 + 0.001)
    tot, vues = 0, 0
    par: dict[str, int] = {}
    for mk, df in data.items():
        c = df["close"].to_numpy(float)
        fut = pd.Series(c).shift(-n_barres).to_numpy() / c - 1
        debut = np.where((fut >= HAUSSE_MIN + cout) & ~(np.r_[False, (fut >= HAUSSE_MIN + cout)[:-1]]))[0]
        ent = signaux.get(mk, {})
        for i in debut:
            tot += 1
            lo = max(0, i - max(1, H // pas))
            qui = [s for s, e in ent.items() if e[lo:i + 1].any()]
            if qui:
                vues += 1
            for s in qui:
                par[s] = par.get(s, 0) + 1
    return {"hausses": tot, "avec_signal": vues, "sans_signal": tot - vues,
            "part_sans_signal": round((tot - vues) / tot, 4) if tot else None, "par_strategie": par}


# ------------------------------------------------------------------------------------------- programme
def etude(data: dict[str, pd.DataFrame], strategies: list[Any], pas: int, limits: HardLimits,
          barres_jour: int) -> dict[str, Any]:
    t0 = time.perf_counter()
    cands, actifs = candidats(data, strategies, barres_jour)
    classes_volatilite(cands)
    idx = Index(cands, sorted(data))
    t1 = time.perf_counter()
    evaluer_gardes(cands, idx, actifs, pas, len(data))
    t2 = time.perf_counter()
    k0 = max(2.0, seuil_tests_multiples(N_STRATEGIES * MARCHES_PRODUCTION))
    for x in cands:
        w = idx.fenetre(x["strategie"], x["ts"], pas)
        x["_propre"] = w["net"][w["m"] == idx.mi[x["marche"]]]
        x["_k"] = k0
    if not cands:
        return {"candidats": 0}
    t_min, t_max = cands[0]["ts"], cands[-1]["ts"]
    coupe = int(t_min + PART_HISTORIQUE * (t_max - t_min))
    per = {"historique": [x for x in cands if x["ts"] < coupe], "inedite": [x for x in cands if x["ts"] >= coupe]}
    res: dict[str, Any] = {"candidats": len(cands), "coupe_ms": coupe, "debut_ms": t_min, "fin_ms": t_max,
                           "seuil_actuel_t": round(k0, 3),
                           "seuil_univers_t": round(max(2.0, seuil_tests_multiples(N_STRATEGIES * len(data))), 3),
                           "duree_gardes_us_par_signal": round((t2 - t1) / max(1, len(cands)) * 1e6, 1)}
    for nom, xs in per.items():
        res[nom] = {"entonnoir_garde_actuelle": entonnoir(xs),
                    "gardes": {g: {"acceptes": resume([x for x in xs if x["gardes"][g]]),
                                   "refuses": resume([x for x in xs if not x["gardes"][g]])} for g in GARDES},
                    "par_strategie": {s: {g: resume([x for x in xs if x["strategie"] == s and x["gardes"][g]])
                                          for g in ("G0", "G2", "EXP", "TOUS")}
                                      for s in sorted({x["strategie"] for x in xs})}}
    res["portefeuille_500"] = {}
    for g in ("G0", "G1", "G2", "G2b", "G3", "EXP"):
        res["portefeuille_500"][g] = {}
        for m in METHODES:
            res["portefeuille_500"][g][m] = {"historique": portefeuille(cands, g, m, limits, jusqu=coupe),
                                             "inedite": portefeuille(cands, g, m, limits, depuis=coupe)}
    res["duree_s"] = round(time.perf_counter() - t0, 1)
    return res


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--markets", default="")
    ap.add_argument("--root", default=os.environ.get("NELYQOR_MARKET_DATA", ""))
    ap.add_argument("--out", default="etude_patch25.json")
    a = ap.parse_args()
    from backend.core.config import ROOT
    root = a.root or str(ROOT / "data" / "market")
    marches = [m for m in a.markets.split(",") if m]
    limits = HardLimits.load()
    out: dict[str, Any] = {"version": "patch25-1", "regles": {
        "fenetre_barres": FENETRE_BARRES, "part_historique": PART_HISTORIQUE, "marches_production": MARCHES_PRODUCTION,
        "gardes": GARDES, "bayes": {k: vars(v) if hasattr(v, "__dict__") else str(v) for k, v in REGLES_BAYES.items()},
        "hausse": {"min": HAUSSE_MIN, "barres_1h": HAUSSE_BARRES}, "capital": str(CAPITAL), "minimum": str(MIN_ORDRE)},
        "avertissement": "Étude historique (passé) : aucune garantie de résultat futur. Un plus grand nombre d'achats "
                         "n'est pas une preuve d'amélioration financière."}
    d1 = charger(root, marches, "1h", 400)
    out["couverture_1h"] = {m: len(df) for m, df in d1.items()}
    strats = build_strategies(load_strategy_params())
    out["strategies_principales"] = etude(d1, strats, H, limits, 24)
    sig1 = {mk: {s.name: s.signals(df).entry for s in strats} for mk, df in d1.items()}
    out["hausses_1h_six_strategies"] = hausses(d1, sig1, H, HAUSSE_BARRES)
    d15 = charger(root, marches, "15m", 2000)
    out["couverture_15m"] = {m: len(df) for m, df in d15.items()}
    if d15:
        if "BTC-EUR" in d15:
            b = d15["BTC-EUR"]["close"]
            for mk, df in d15.items():
                d15[mk] = df.assign(bench_close=b.reindex(df.index).ffill().to_numpy())
        prec = [cls() for cls in STRATEGIES_PRECOCES.values()]
        out["detection_precoce_15m"] = etude(d15, prec, Q, limits, 96)
        sig15 = {mk: {s.name: s.signals(df).entry for s in prec} for mk, df in d15.items()}
        out["hausses_15m_detection_precoce"] = hausses(d15, sig15, Q, 4 * HAUSSE_BARRES)
        # mêmes hausses vues par les six stratégies (signal horaire ramené sur la grille de 15 min, causal)
        sig_h15 = {}
        for mk, df in d15.items():
            if mk not in d1:
                continue
            idx = np.asarray(df.index, dtype="int64")
            pos = np.searchsorted(np.asarray(d1[mk].index, dtype="int64") + H, idx, side="right") - 1
            sig_h15[mk] = {s: np.where(pos >= 0, e[np.clip(pos, 0, len(e) - 1)], False) for s, e in sig1[mk].items()}
        out["hausses_15m_six_strategies"] = hausses({m: d15[m] for m in sig_h15}, sig_h15, Q, 4 * HAUSSE_BARRES)
    out["ressources"] = {"rss_max_mo": round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024, 1)}
    Path(a.out).write_text(json.dumps(out, indent=1, default=str, ensure_ascii=False))
    print(json.dumps({k: v for k, v in out.items() if k.startswith(("hausses", "couverture", "ressources"))},
                     indent=1, default=str, ensure_ascii=False)[:4000])
    for cle in ("strategies_principales", "detection_precoce_15m"):
        r = out.get(cle) or {}
        print(f"\n=== {cle} : {r.get('candidats')} signaux, seuil actuel t = {r.get('seuil_actuel_t')}")
        for per in ("historique", "inedite"):
            if per not in r:
                continue
            print(f"--- {per}")
            for g in GARDES:
                a_ = r[per]["gardes"][g]["acceptes"]
                print(f"  {g:5s} acceptés={a_.get('n', 0):5d} moy={a_.get('moyenne_nette')} t={a_.get('t')} "
                      f"faux={a_.get('faux_signaux')} somme={a_.get('somme_nette')}")
        for g, ms in (r.get("portefeuille_500") or {}).items():
            for m, v in ms.items():
                print(f"  500 € {g:4s} {m:11s} hist={v['historique']['capital_final']} ({v['historique']['transactions']}) "
                      f"inédit={v['inedite']['capital_final']} ({v['inedite']['transactions']}) "
                      f"pertemax={v['inedite']['perte_maximale']}")


if __name__ == "__main__":
    main()

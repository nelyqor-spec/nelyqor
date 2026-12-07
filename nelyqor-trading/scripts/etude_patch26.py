#!/usr/bin/env python3
"""PATCH 26 — Étude approfondie de la stratégie Rebound sur données Bitvavo RÉELLES (laboratoire uniquement).

Trois jeux de données, séparés AVANT l'évaluation :
- DEV : 30 marchés, 2024-12 → 2026-12 (déjà exploités aux patchs 20 à 25) : conception des variantes et SÉLECTION ;
- TEST_A (inédit temporel) : les MÊMES 30 marchés, historique ANTÉRIEUR au 2024-12-08 (jamais utilisé) ;
- TEST_B (inédit transversal) : 50 autres marchés EUR (hors cryptomonnaies stables), jamais évalués pour Rebound.
Règle de sélection PRÉ-ENREGISTRÉE : la configuration (variante × sortie) dont la borne basse de l'intervalle de
confiance à 95 % (bootstrap par semaines) de l'espérance nette par position est la plus haute sur DEV, avec au moins
100 positions. Elle est évaluée UNE fois sur TEST_A et TEST_B. Critère de succès pré-enregistré : espérance nette
positive sur TEST_A ET TEST_B, et t (erreurs regroupées par jour) ≥ 2 sur l'ensemble TEST_A + TEST_B.

Tous les résultats sont NETS : frais taker 0,25 % par ordre, demi-écart max(0,05 % ; estimation Abdi-Ranaldo du
marché), glissement 0,10 % par ordre, latence d'une bougie ; robustesse en conditions dégradées.

  python scripts/etude_patch26.py --dev DIR --ancien DIR --autres DIR --marches-vus a,b --marches-autres c,d --out reports/patch26
  python scripts/etude_patch26.py ... --timing   (étude du moment d'entrée en 1 min / 5 min / 10 min : API publique)
"""
from __future__ import annotations

import argparse
import itertools
import json
import math
import sys
import time
import urllib.request
from dataclasses import replace
from pathlib import Path
from statistics import NormalDist
from typing import Any

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.data.store import CandleStore  # noqa: E402
from backend.features.indicators import atr  # noqa: E402
from backend.portfolio import garde_bayes as GB  # noqa: E402
from backend.strategies.cycle import Regles, simuler  # noqa: E402
from backend.strategies.rebond import VARIANTES, ReboundVariante, caracteristiques, ecart_abdi_ranaldo  # noqa: E402

H = 3_600_000
COUPURE_A = 1733616000000          # 2024-12-08 00:00 UTC : tout ce qui précède n'a jamais été utilisé
DEBUT_DEV = 1733616000000
K_MOTEUR = 3.8                     # seuil t du moteur mesuré au patch 25 (Bonferroni sur stratégies × marchés)
SORTIES: dict[str, dict[str, Any]] = {
    "standard": {}, "suiveur_active": {"sortie": "suiveur_active"}, "securise_suiveur": {"sortie": "securise_suiveur"},
    "essoufflement_suiveur": {"sortie": "essoufflement_suiveur"}, "partiel": {"sortie": "partiel"},
    "court24": {"max_bars": 24}, "long96": {"max_bars": 96},
}
N = NormalDist()


# ------------------------------------------------------------------------------------------------ données
def charger(root: str, marches: list[str], unite: str, avant: int | None = None, apres: int | None = None,
            minimum: int = 1500) -> dict[str, pd.DataFrame]:
    st = CandleStore(root)
    out = {}
    for m in marches:
        try:
            df = st.load_real(m, unite)
        except Exception as exc:  # noqa: BLE001
            print("marché ignoré (aucune donnée)", m, exc)
            continue
        if avant is not None:
            df = df[df.index < avant]
        if apres is not None:
            df = df[df.index >= apres - 400 * H]        # préchauffage des indicateurs, aucun signal avant `apres`
        if len(df) >= minimum:
            out[m] = df
    return out


# ------------------------------------------------------------------------------------------------ positions
def positions(data: dict[str, pd.DataFrame], code: str, sortie: str, apres: int | None = None,
              degradees: bool = False, latence_plus: int = 0) -> list[dict[str, Any]]:
    v = VARIANTES[code]
    cfg = dict(SORTIES[sortie])
    params = {"max_bars": cfg.pop("max_bars")} if "max_bars" in cfg else None
    s = ReboundVariante(v, params)
    out = []
    for m, df in data.items():
        de = max(0.0005, ecart_abdi_ranaldo(df) / 2)
        r = Regles(demi_ecart=de, **cfg)
        if degradees:
            r = r.degradees()
        if latence_plus:
            r = replace(r, latence=r.latence + latence_plus)
        sig = s.signals(df)
        a = atr(*(df[k].to_numpy(dtype=float) for k in ("high", "low", "close")))
        ts = df.index.to_numpy(dtype=np.int64)
        debut = int(np.searchsorted(ts, apres)) if apres is not None else 0
        for t in simuler(df, sig, r, debut=debut, atr_v=a):
            px = t["px_entree"]
            out.append({"marche": m, "ts": int(ts[t["signal"]]), "ts_sortie": int(ts[t["sortie"]]), "net": t["net"],
                        "brut": t["brut"], "barres": t["barres"], "raison": t["raison"], "i": t["signal"],
                        "perte_stop": max(0.0, (px - t["stop_initial"]) / px) + r.frais * 2 + 2 * (de + r.glissement),
                        "vol": float(a[t["signal"]] / df["close"].iloc[t["signal"]])})
    out.sort(key=lambda x: x["ts"])
    return out


# ------------------------------------------------------------------------------------------------ statistiques
def t_groupe(x: np.ndarray, g: np.ndarray) -> tuple[float, float]:
    """Moyenne et t avec erreurs regroupées (positions d'un même jour corrélées : chute générale du marché)."""
    n = len(x)
    if n < 3:
        return (float(x.mean()) if n else 0.0), 0.0
    m = float(x.mean())
    e = x - m
    s = pd.Series(e).groupby(g).sum().to_numpy()
    G = len(s)
    if G < 2:
        return m, 0.0
    var = float((s ** 2).sum()) / n ** 2 * G / (G - 1)
    return m, (m / math.sqrt(var) if var > 0 else 0.0)


def bootstrap_semaines(x: np.ndarray, semaines: np.ndarray, b: int = 2000, graine: int = 26) -> tuple[float, float]:
    if len(x) < 5:
        return float("nan"), float("nan")
    rng = np.random.default_rng(graine)
    u, inv = np.unique(semaines, return_inverse=True)
    sommes = np.bincount(inv, weights=x, minlength=len(u))
    nb = np.bincount(inv, minlength=len(u)).astype(float)
    tirs = rng.integers(0, len(u), size=(b, len(u)))
    moy = sommes[tirs].sum(1) / np.maximum(nb[tirs].sum(1), 1)
    return float(np.quantile(moy, 0.025)), float(np.quantile(moy, 0.975))


def resume(tr: list[dict[str, Any]], mois: float | None = None) -> dict[str, Any]:
    if not tr:
        return {"n": 0}
    x = np.array([t["net"] for t in tr])
    jours = np.array([t["ts"] // 86_400_000 for t in tr])
    m, t = t_groupe(x, jours)
    lo, hi = bootstrap_semaines(x, jours // 7)
    pos = pd.Series(x).groupby([t_["marche"] for t_ in tr]).mean()
    srt = np.sort(x)
    out = {"n": len(x), "net_moyen": round(m, 5), "net_median": round(float(np.median(x)), 5),
           "brut_moyen": round(float(np.mean([t_["brut"] for t_ in tr])), 5), "t_jour": round(t, 2),
           "ic95": [round(lo, 5), round(hi, 5)], "gagnantes": round(float((x > 0).mean()), 3),
           "pire": round(float(x.min()), 4), "p05": round(float(np.quantile(x, 0.05)), 4),
           "meilleure": round(float(x.max()), 4),
           "facteur_profit": round(float(x[x > 0].sum() / -x[x < 0].sum()), 3) if (x < 0).any() else None,
           "sans_5_meilleures": round(float(srt[:-5].mean()), 5) if len(x) > 10 else None,
           "marches": int(len(pos)), "marches_positifs": round(float((pos > 0).mean()), 3),
           "duree_mediane_h": float(np.median([t_["barres"] for t_ in tr])),
           "sorties": pd.Series([t_["raison"] for t_ in tr]).value_counts().to_dict()}
    if mois:
        out["par_marche_par_mois"] = round(len(x) / max(1, out["marches"]) / mois, 3)
    return out


def par_annee(tr: list[dict[str, Any]]) -> dict[str, Any]:
    d = pd.DataFrame(tr)
    if d.empty:
        return {}
    d["an"] = pd.to_datetime(d["ts"], unit="ms", utc=True).dt.year
    return {str(a): {"n": int(len(g)), "net_moyen": round(float(g["net"].mean()), 5)} for a, g in d.groupby("an")}


def sharpe_deflate(x: np.ndarray, sr_essais: list[float]) -> dict[str, float]:
    """Sharpe dégonflé (Bailey et López de Prado, 2014) de la configuration retenue parmi N essais."""
    n, sr = len(x), float(x.mean() / x.std(ddof=1))
    k = len(sr_essais)
    v = float(np.var(sr_essais, ddof=1)) if k > 1 else 0.0
    g = 0.5772156649
    sr0 = math.sqrt(v) * ((1 - g) * N.inv_cdf(1 - 1 / k) + g * N.inv_cdf(1 - 1 / (k * math.e))) if k > 1 else 0.0
    sk = float(pd.Series(x).skew())
    ku = float(pd.Series(x).kurt()) + 3
    den = math.sqrt(max(1e-12, 1 - sk * sr + (ku - 1) / 4 * sr * sr))
    return {"sharpe_par_position": round(sr, 4), "sharpe_seuil_essais": round(sr0, 4), "essais": k,
            "dsr": round(N.cdf((sr - sr0) * math.sqrt(n - 1) / den), 4)}


def pbo(matrice: np.ndarray) -> float:
    """Probabilité de sur-apprentissage du backtest (CSCV, Bailey et al. 2017) : configurations × blocs temporels."""
    s = matrice.shape[1]
    lam = []
    for is_ in itertools.combinations(range(s), s // 2):
        oos = [j for j in range(s) if j not in is_]
        a = np.nanmean(matrice[:, list(is_)], axis=1)
        b = np.nanmean(matrice[:, oos], axis=1)
        if np.all(np.isnan(a)):
            continue
        best = int(np.nanargmax(a))
        rang = (np.sum(b[~np.isnan(b)] < b[best]) + 0.5) / (np.sum(~np.isnan(b)) + 1)
        lam.append(math.log(rang / (1 - rang)))
    return round(float(np.mean(np.array(lam) <= 0)), 3) if lam else float("nan")


# ------------------------------------------------------------------------------------------------ gardes
def gardes(tr: list[dict[str, Any]], bornes_vol: tuple[float, float]) -> dict[str, Any]:
    """Walk-forward : pour chaque signal, décision prise avec les SEULES positions déjà clôturées.
    - moteur : même marché, fenêtre 3000 h, ≥ 20 cycles, moyenne > 0 et t ≥ 3,8 (garde actuelle) ;
    - mutualisée : loi commune de la stratégie sur les AUTRES marchés (positions clôturées, historique complet),
      a posteriori du marché ; acceptée si espérance > 0 avec probabilité ≥ 0,90 (≥ 100 cycles, ≥ 5 marchés) ;
    - mutualisée par classe : même calcul, seulement entre marchés de volatilité comparable (tiers fixés sur DEV)."""
    def classe(v: float) -> int:
        return 0 if v < bornes_vol[0] else 1 if v < bornes_vol[1] else 2

    res: dict[str, list[dict[str, Any]]] = {"aucune": [], "moteur": [], "mutualisee_090": [], "mutualisee_080": [],
                                            "classe_090": []}
    probas: list[float | None] = []
    n_meme: list[int] = []
    for t in tr:
        hist = [u for u in tr if u["ts_sortie"] < t["ts"]]
        res["aucune"].append(t)
        meme = np.array([u["net"] for u in hist if u["marche"] == t["marche"] and u["ts"] >= t["ts"] - 3000 * H])
        n_meme.append(len(meme))
        if len(meme) >= 20 and meme.mean() > 0 and meme.mean() / (meme.std(ddof=1) / math.sqrt(len(meme))) >= K_MOTEUR:
            res["moteur"].append(t)
        p = None
        ct = classe(t["vol"])
        for cle, filtre in (("mut", lambda u: True), ("cls", lambda u, ct=ct: classe(u["vol"]) == ct)):
            autres = pd.DataFrame([{"m": u["marche"], "x": u["net"]} for u in hist
                                   if u["marche"] != t["marche"] and filtre(u)])
            if autres.empty:
                continue
            g = autres.groupby("m")["x"]
            loi = GB.loi_commune_stats(g.size().to_numpy(), g.mean().to_numpy(),
                                       g.apply(lambda s: float(((s - s.mean()) ** 2).sum())).to_numpy())
            if loi is None or loi["n_total"] < 100 or loi["marches"] < 5:
                continue
            post = GB.a_posteriori_resume(len(meme), float(meme.mean()) if len(meme) else 0.0, loi)
            if cle == "mut":
                p = post["proba_positive"]
                if post["moyenne"] > 0 and p >= 0.90:
                    res["mutualisee_090"].append(t)
                if post["moyenne"] > 0 and p >= 0.80:
                    res["mutualisee_080"].append(t)
            elif post["moyenne"] > 0 and post["proba_positive"] >= 0.90:
                res["classe_090"].append(t)
        probas.append(p)
        t["proba"] = p
    out: dict[str, Any] = {k: resume(v) for k, v in res.items()}
    x = np.array([t["net"] for t in tr])
    nm = np.array(n_meme)
    out["blocage_moteur"] = {
        "cycles_meme_marche_3000h_median": float(np.median(nm)) if len(nm) else None,
        "cycles_meme_marche_3000h_max": int(nm.max()) if len(nm) else None,
        "part_signaux_avec_20_cycles": round(float((nm >= 20).mean()), 4) if len(nm) else None,
        # effectif nécessaire pour t ≥ 3,8 si l'espérance et la dispersion observées étaient exactes
        "cycles_necessaires_t_3_8": (round(float((K_MOTEUR * x.std(ddof=1) / x.mean()) ** 2))
                                     if len(x) > 2 and x.mean() > 0 else None),
        "signaux_par_marche_par_an": round(len(x) / max(1, len({t["marche"] for t in tr}))
                                           / max(1e-9, (max(t["ts"] for t in tr) - min(t["ts"] for t in tr))
                                                 / (365.25 * 86_400_000)), 2) if len(x) > 1 else None}
    return out


# ------------------------------------------------------------------------------------------------ portefeuille
def portefeuille(tr: list[dict[str, Any]], mode: str, capital: float = 500.0) -> dict[str, Any]:
    """Portefeuille fictif de 500 € : positions dans l'ordre chronologique, une par marché, liquidités limitées.
    fixe10 : 10 % du capital ; risque1 : perte au stop = 1 % du capital (≤ 25 %) ; adaptatif : 0,5 à 1,5 % selon
    la probabilité a posteriori (positions acceptées par la garde mutualisée seulement). Minimum d'ordre 5 €."""
    ev = []
    for k, t in enumerate(tr):
        if mode == "adaptatif" and not (t.get("proba") is not None and t["proba"] >= 0.80):
            continue
        ev.append((t["ts"] + H, 1, k))
        ev.append((t["ts_sortie"], 0, k))
    ev.sort()
    cash, eq, pic, dd, ouvert, pris, pires = capital, capital, capital, 0.0, {}, 0, []
    occ: set[str] = set()
    for _, typ, k in ev:
        t = tr[k]
        if typ == 1:
            if t["marche"] in occ:
                continue
            if mode == "fixe10":
                mt = 0.10 * eq
            else:
                rp = 0.01 if mode == "risque1" else 0.005 + 0.01 * min(1.0, max(0.0, (t["proba"] - 0.80) / 0.15))
                mt = min(0.25 * eq, rp * eq / max(t["perte_stop"], 1e-4))
            mt = min(mt, cash)
            if mt < 5:
                continue
            cash -= mt
            ouvert[k] = mt
            occ.add(t["marche"])
            pris += 1
        elif k in ouvert:
            mt = ouvert.pop(k)
            gain = mt * t["net"]
            cash += mt + gain
            eq += gain
            occ.discard(t["marche"])
            pires.append(gain)
            pic = max(pic, eq)
            dd = max(dd, 1 - eq / pic)
    return {"final_eur": round(eq, 2), "rendement": round(eq / capital - 1, 4), "positions": pris,
            "baisse_max": round(dd, 4), "pire_position_eur": round(min(pires), 2) if pires else None}


# ------------------------------------------------------------------------------------------------ vrais/faux rebonds
def discrimination(data: dict[str, pd.DataFrame], apres: int | None) -> dict[str, Any]:
    """Pour chaque signal d'origine : « vrai rebond » = position nette positive. Précision et rappel de chaque filtre."""
    tr = positions(data, "R0", "standard", apres)
    feats = {m: caracteristiques(df) for m, df in data.items()}
    vrai = np.array([t["net"] > 0 for t in tr])
    out = {"signaux": len(tr), "vrais_rebonds": round(float(vrai.mean()), 3) if len(tr) else None, "filtres": {}}
    regles = {
        "cloture_au_dessus_moyenne": lambda f, i: f["au_dessus_ema"][i],
        "deceleration": lambda f, i: f["deceleration"][i],
        "volume_relatif_0_8": lambda f, i: np.nan_to_num(f["vrel"][i]) >= 0.8,
        "cloture_haute_0_5": lambda f, i: np.nan_to_num(f["clv"][i]) >= 0.5,
        "capitulation_5_5": lambda f, i: f["capitulation"][i] >= 5.5,
        "confirmation_0_75_3_atr": lambda f, i: 0.75 <= f["extension"][i] <= 3,
        "contexte_4h": lambda f, i: f["contexte_4h"][i],
        "chute_16": lambda f, i: f["drop"][i] > 0.16,
    }
    for nom, fn in regles.items():
        garde = np.array([bool(fn(feats[t["marche"]], t["i"])) for t in tr])
        if not garde.any():
            continue
        x = np.array([t["net"] for t in tr])
        out["filtres"][nom] = {"gardes": int(garde.sum()), "precision": round(float(vrai[garde].mean()), 3),
                               "rappel": round(float(garde[vrai].mean()), 3) if vrai.any() else None,
                               "net_gardes": round(float(x[garde].mean()), 5),
                               "net_ecartes": round(float(x[~garde].mean()), 5) if (~garde).any() else None}
    return out


# ------------------------------------------------------------------------------------------------ moment d'entrée
def bougies_1m(m: str, debut: int, cache: dict[str, Any]) -> list[list[float]]:
    cle = f"{m}:{debut}"
    if cle in cache:
        return cache[cle]
    url = f"https://api.bitvavo.com/v2/{m}/candles?interval=1m&limit=120&start={debut}&end={debut + 120 * 60_000}"
    for essai in range(4):
        try:
            rows = json.load(urllib.request.urlopen(url, timeout=20))
            break
        except Exception:  # noqa: BLE001
            time.sleep(1 + essai)
    else:
        rows = []
    rows = sorted([[int(r[0]), *map(float, r[1:6])] for r in rows])
    cache[cle] = rows
    time.sleep(0.06)
    return rows


def timing(tr: list[dict[str, Any]], cache: dict[str, Any], r: Regles = Regles()) -> dict[str, Any]:
    """Entrée de référence : ouverture de l'heure suivant le signal (règle du moteur). Variantes sur bougies 1 min :
    attendre la 1re bougie 5 min haussière (≤ 60 min) ; attendre un repli de 10 min (achat à la 10e minute si la
    clôture est sous l'ouverture de référence) ; ordre limité −0,5 % pendant 60 min (frais faiseur, sinon pas d'achat).
    La sortie (prix et instant) reste celle de la position horaire : seul l'écart d'entrée est mesuré, frais compris."""
    cout = r.demi_ecart + r.glissement
    res: dict[str, list[float]] = {"attente_5m_haussiere": [], "attente_10m": [], "limite_05": []}
    base, lim_net = [], []                                   # net de référence ; net avec ordre limité (0 si raté)
    rate = []
    for t in tr:
        rows = bougies_1m(t["marche"], t["ts"] + H, cache)
        if len(rows) < 30 or rows[0][0] - (t["ts"] + H) > 5 * 60_000:
            continue
        o = np.array([x[1] for x in rows])
        lo = np.array([x[3] for x in rows])
        c = np.array([x[4] for x in rows])
        ref = o[0] * (1 + cout) * (1 + r.frais)
        sortie_nette = (1 + t["net"]) * ref                     # produit net de la vente pour 1 unité achetée à ref
        px = None
        for j in range(0, min(60, len(c)) - 5, 5):              # 1re bougie de 5 min haussière
            if c[j + 4] > o[j]:
                px = o[j + 5] if j + 5 < len(o) else None
                break
        px = px if px is not None else (o[60] if len(o) > 60 else o[-1])
        res["attente_5m_haussiere"].append(sortie_nette / (px * (1 + cout) * (1 + r.frais)) - 1 - t["net"])
        px10 = o[10] if len(o) > 10 else o[-1]
        res["attente_10m"].append(sortie_nette / (px10 * (1 + cout) * (1 + r.frais)) - 1 - t["net"])
        base.append(t["net"])
        lim = o[0] * 0.995
        if (lo[:60] < lim * (1 - r.traverse)).any():
            d = sortie_nette / (lim * (1 + r.frais_maker)) - 1 - t["net"]
            res["limite_05"].append(d)
            lim_net.append(t["net"] + d)
        else:
            rate.append(t["net"])
            lim_net.append(0.0)
    out: dict[str, Any] = {"positions_mesurees": len(base),
                           "net_reference_moyen": round(float(np.mean(base)), 5) if base else None}
    for k in ("attente_5m_haussiere", "attente_10m", "limite_05"):
        x = np.array(res[k])
        out[k] = {"n": len(x), "gain_moyen_vs_reference": round(float(x.mean()), 5) if len(x) else None,
                  "part_ameliorees": round(float((x > 0).mean()), 3) if len(x) else None}
    out["limite_05"]["non_remplis"] = len(rate)
    out["limite_05"]["net_moyen_des_non_remplis"] = round(float(np.mean(rate)), 5) if rate else None
    out["limite_05"]["net_moyen_par_signal"] = round(float(np.mean(lim_net)), 5) if lim_net else None
    return out


# ------------------------------------------------------------------------------------------------ principal
def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dev", required=True)
    ap.add_argument("--ancien", required=True)
    ap.add_argument("--autres", required=True)
    ap.add_argument("--marches-vus", required=True)
    ap.add_argument("--marches-autres", required=True)
    ap.add_argument("--out", default="reports/patch26")
    ap.add_argument("--timing", action="store_true")
    ap.add_argument("--cache-1m", default="")
    a = ap.parse_args()
    vus, autres = a.marches_vus.split(","), a.marches_autres.split(",")
    t0 = time.time()
    jeux = {"DEV": (charger(a.dev, vus, "1h", apres=DEBUT_DEV), DEBUT_DEV),
            "TEST_A": (charger(a.ancien, vus, "1h", avant=COUPURE_A), None),
            "TEST_B": (charger(a.autres, autres, "1h"), None)}
    jeux15 = {"DEV": charger(a.dev, vus, "15m", apres=DEBUT_DEV, minimum=6000),
              "TEST_A": charger(a.ancien, vus, "15m", avant=COUPURE_A, minimum=6000)}
    out: dict[str, Any] = {"methode": __doc__, "jeux": {}}
    for nom, (d, ap_) in jeux.items():
        ts = [int(df.index[0]) for df in d.values()] + [int(df.index[-1]) for df in d.values()]
        mois = sum((int(df.index[-1]) - max(int(df.index[0]) + 400 * H, ap_ or 0)) for df in d.values()) / len(d) / (30.4 * 86_400_000)
        out["jeux"][nom] = {"marches": len(d), "debut": pd.Timestamp(min(ts), unit="ms").isoformat(),
                            "fin": pd.Timestamp(max(ts), unit="ms").isoformat(), "mois_moyens": round(mois, 1)}
    print("données chargées", {k: v["marches"] for k, v in out["jeux"].items()}, round(time.time() - t0), "s")

    # 1) toutes les configurations sur DEV, TEST_A, TEST_B
    configs = [(v, s) for v in VARIANTES if VARIANTES[v].echelle == 1 for s in SORTIES]
    tous: dict[str, dict[str, list[dict[str, Any]]]] = {}
    out["configurations"] = {}
    for nom, (d, ap_) in jeux.items():
        tous[nom] = {}
        for v, s in configs:
            tr = positions(d, v, s, ap_)
            tous[nom][f"{v}|{s}"] = tr
            out["configurations"].setdefault(f"{v}|{s}", {})[nom] = resume(tr, out["jeux"][nom]["mois_moyens"])
        print(nom, "configurations", round(time.time() - t0), "s")
    for nom, d in jeux15.items():
        if not d:
            continue
        ap_ = DEBUT_DEV if nom == "DEV" else None
        for s in ("standard", "suiveur_active", "securise_suiveur"):
            tr = positions(d, "R15", s, ap_)
            out["configurations"].setdefault(f"R15|{s}", {})[nom] = resume(tr)
    # 2) sélection pré-enregistrée sur DEV
    elig = {k: v["DEV"] for k, v in out["configurations"].items() if "DEV" in v and v["DEV"].get("n", 0) >= 100
            and not k.startswith("R15")}
    choix = max(elig, key=lambda k: elig[k]["ic95"][0])
    out["selection"] = {"regle": "borne basse IC95 maximale sur DEV, n ≥ 100", "configuration": choix,
                        "dev": elig[choix]}
    sr = [np.mean([t["net"] for t in tr]) / np.std([t["net"] for t in tr], ddof=1)
          for tr in tous["DEV"].values() if len(tr) > 10]
    out["selection"]["sharpe_deflate_dev"] = sharpe_deflate(np.array([t["net"] for t in tous["DEV"][choix]]), sr)
    # PBO : 10 blocs temporels de DEV
    ks = [k for k in tous["DEV"] if len(tous["DEV"][k]) >= 30]
    bords = np.linspace(DEBUT_DEV, max(t["ts"] for k in ks for t in tous["DEV"][k]) + 1, 11)
    mat = np.full((len(ks), 10), np.nan)
    for i, k in enumerate(ks):
        d = pd.DataFrame(tous["DEV"][k])
        b = np.digitize(d["ts"], bords) - 1
        for j in range(10):
            if (b == j).sum() >= 3:
                mat[i, j] = d["net"][b == j].mean()
    out["selection"]["pbo_dev"] = pbo(mat)
    # 3) évaluation unique sur les données inédites
    ev = {}
    for nom in ("TEST_A", "TEST_B"):
        ev[nom] = {"selection": out["configurations"][choix][nom], "origine": out["configurations"]["R0|standard"][nom]}
    comb = tous["TEST_A"][choix] + tous["TEST_B"][choix]
    x = np.array([t["net"] for t in comb])
    m, tt = t_groupe(x, np.array([t["ts"] // 86_400_000 for t in comb])) if len(x) else (0.0, 0.0)
    ev["combine"] = {"n": len(x), "net_moyen": round(m, 5), "t_jour": round(tt, 2)}
    ev["succes_pre_enregistre"] = bool(ev["TEST_A"]["selection"].get("net_moyen", -1) > 0
                                       and ev["TEST_B"]["selection"].get("net_moyen", -1) > 0 and tt >= 2)
    out["evaluation_inedite"] = ev
    # 4) robustesse (origine et sélection) : coûts dégradés, latence +1, par année
    rob: dict[str, Any] = {}
    for k in dict.fromkeys(["R0|standard", choix]):
        v, s = k.split("|")
        rob[k] = {}
        for nom, (d, ap_) in jeux.items():
            rob[k][nom] = {"degradees": resume(positions(d, v, s, ap_, degradees=True)),
                           "latence_plus_1": resume(positions(d, v, s, ap_, latence_plus=1)),
                           "par_annee": par_annee(tous[nom][k])}
    out["robustesse"] = rob
    # 5) gardes en walk-forward + portefeuille de 500 €
    vols = np.array([t["vol"] for t in tous["DEV"]["R0|standard"]])
    bornes = (float(np.quantile(vols, 1 / 3)), float(np.quantile(vols, 2 / 3)))
    out["gardes"], out["portefeuille_500"] = {"bornes_volatilite_dev": bornes}, {}
    for k in dict.fromkeys(["R0|standard", choix]):
        out["gardes"][k], out["portefeuille_500"][k] = {}, {}
        for nom in jeux:
            tr = [dict(t) for t in tous[nom][k]]
            out["gardes"][k][nom] = gardes(tr, bornes)
            out["portefeuille_500"][k][nom] = {md: portefeuille(tr, md) for md in ("fixe10", "risque1", "adaptatif")}
        print("gardes", k, round(time.time() - t0), "s")
    # 6) vrais / faux rebonds
    out["discrimination"] = {nom: discrimination(d, ap_) for nom, (d, ap_) in jeux.items()}
    # 7) moment d'entrée 1 / 5 / 10 min (bougies 1 min réelles, API publique)
    if a.timing:
        cache: dict[str, Any] = {}
        cp = Path(a.cache_1m) if a.cache_1m else None
        if cp and cp.exists():
            cache = json.loads(cp.read_text())
        out["moment_entree"] = {}
        for nom in ("TEST_A", "TEST_B", "DEV"):
            out["moment_entree"][nom] = timing(tous[nom]["R0|standard"], cache)
            if cp:
                cp.write_text(json.dumps(cache))
            print("timing", nom, round(time.time() - t0), "s")
    out["duree_s"] = round(time.time() - t0)
    Path(a.out).mkdir(parents=True, exist_ok=True)
    Path(a.out, "etude_patch26.json").write_text(json.dumps(out, indent=1, ensure_ascii=False, default=str))
    lignes = [f"{k:34s} " + "  ".join(f"{n}: n={v.get(n, {}).get('n', 0):4d} net={v.get(n, {}).get('net_moyen', 0):+.4f} "
                                       f"t={v.get(n, {}).get('t_jour', 0):+.2f}" for n in ("DEV", "TEST_A", "TEST_B"))
              for k, v in out["configurations"].items()]
    Path(a.out, "etude_patch26.txt").write_text("\n".join(lignes) + "\n\nSélection : " + choix + "\n"
                                                + json.dumps(ev, ensure_ascii=False, indent=1))
    print("\n".join(lignes))
    print("sélection", choix, json.dumps(ev, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

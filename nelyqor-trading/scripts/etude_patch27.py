"""PATCH 27 — étude de LABORATOIRE (aucun effet sur le moteur) sur bougies 1 h RÉELLES Bitvavo.

Pré-enregistré avant toute exécution (rien n'est ajusté après lecture des résultats) :
1. Indicateurs testés SÉPARÉMENT comme déclencheurs d'achat (règles classiques, paramètres standards, aucun réglage) :
   RSI 14 repassant au-dessus de 30 ; MACD (12, 26, 9) histogramme repassant positif ; MFI 14 repassant au-dessus de
   20 ; OBV repassant au-dessus de sa moyenne 20 avec clôture au-dessus de l'EMA 20 ; stochastique 14/3 %K croisant %D
   sous 20 ; Bollinger 20/2 clôture repassant au-dessus de la bande basse. Chacun BRUT et ALIGNÉ sur la tendance
   supérieure (EMA 200 h montante sur 24 h et clôture au-dessus : ≈ EMA 50 en 4 h).
2. Sorties comparées sur les mêmes entrées (tous les indicateurs alignés, mis en commun) : stop 2 / 2,5 / 3 ATR, stop
   suiveur activé, sécurisation au prix de revient frais compris, essoufflement, sortie Heikin Ashi (SIGNAL calculé sur
   les bougies Heikin Ashi, EXÉCUTION au prix réel de l'ouverture suivante), invalidation de tendance (clôture sous
   l'EMA 50). Aucun stop n'est jamais abaissé (moteur de simulation commun `strategies.cycle.simuler`).
3. Budgets de risque 0,25 / 0,5 / 0,75 / 1 % par position sur un portefeuille fictif de 500 €, exposition totale
   plafonnée à 10 % (règle du mode expérimental), minimum d'ordre Bitvavo 5 € frais compris, sans levier.
Coûts : frais preneur 0,25 % par ordre, demi-écart estimé (Abdi-Ranaldo), glissement 10 points de base, latence d'une
bougie. Périodes : DEV (données récentes), TEST_A (2020–2024, mêmes marchés, jamais utilisées pour choisir), TEST_B
(50 autres marchés). Critère de succès pré-enregistré : moyenne nette > 0 avec t (erreurs regroupées par jour) > 2 sur
TEST_A ET TEST_B, après correction pour le nombre de configurations essayées (Bonferroni). Sinon : aucun avantage
démontré, rien n'est proposé au moteur.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import math
import sys
import time
from dataclasses import replace
from pathlib import Path
from statistics import NormalDist
from types import SimpleNamespace
from typing import Any

import numpy as np
import pandas as pd

RACINE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RACINE))

from backend.features.indicators import atr, bollinger, ema, macd, rsi  # noqa: E402
from backend.strategies.cycle import Regles, simuler  # noqa: E402

_spec = importlib.util.spec_from_file_location("etude_patch26", RACINE / "scripts" / "etude_patch26.py")
assert _spec and _spec.loader
E26 = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(E26)

H = 3_600_000
MAX_BARS = 48
INDICATEURS = ("RSI", "MACD", "MFI", "OBV", "STOCH", "BOLLINGER")
SORTIES: dict[str, dict[str, Any]] = {
    "stop_2atr": {"stop_atr": 2.0}, "stop_2.5atr (actuel)": {"stop_atr": 2.5}, "stop_3atr": {"stop_atr": 3.0},
    "suiveur_active": {"sortie": "suiveur_active"}, "securise_frais": {"sortie": "securise"},
    "essoufflement": {"sortie": "essoufflement"}, "heikin_ashi": {}, "invalidation_tendance": {},
}
BUDGETS = (0.0025, 0.005, 0.0075, 0.01)
N = NormalDist()


# ------------------------------------------------------------------------------------------------ indicateurs
def _croise_haut(a: np.ndarray, b: np.ndarray | float) -> np.ndarray:
    bb = np.broadcast_to(b, a.shape)
    x = np.zeros(len(a), bool)
    x[1:] = (a[1:] > bb[1:]) & (a[:-1] <= bb[:-1])
    return x & np.isfinite(a)


def mfi(h: np.ndarray, lo: np.ndarray, c: np.ndarray, v: np.ndarray, n: int = 14) -> np.ndarray:
    tp = (h + lo + c) / 3
    flux = tp * v
    d = np.r_[0.0, np.diff(tp)]
    pos = pd.Series(np.where(d > 0, flux, 0.0)).rolling(n).sum().to_numpy()
    neg = pd.Series(np.where(d < 0, flux, 0.0)).rolling(n).sum().to_numpy()
    with np.errstate(divide="ignore", invalid="ignore"):
        return 100 - 100 / (1 + pos / np.where(neg > 0, neg, np.nan))


def obv(c: np.ndarray, v: np.ndarray) -> np.ndarray:
    return np.cumsum(np.sign(np.r_[0.0, np.diff(c)]) * v)


def stochastique(h: np.ndarray, lo: np.ndarray, c: np.ndarray, n: int = 14, d: int = 3) -> tuple[np.ndarray, np.ndarray]:
    hh = pd.Series(h).rolling(n).max().to_numpy()
    ll = pd.Series(lo).rolling(n).min().to_numpy()
    with np.errstate(divide="ignore", invalid="ignore"):
        k = 100 * (c - ll) / np.where(hh > ll, hh - ll, np.nan)
    return k, pd.Series(k).rolling(d).mean().to_numpy()


def heikin_ashi_rouge(df: pd.DataFrame) -> np.ndarray:
    """SIGNAL seulement : bougie Heikin Ashi rouge après une verte (les prix exécutés restent les prix réels)."""
    o, h, lo, c = (df[k].to_numpy(float) for k in ("open", "high", "low", "close"))
    hc = (o + h + lo + c) / 4
    ho = np.empty_like(hc)
    ho[0] = (o[0] + c[0]) / 2
    for i in range(1, len(hc)):
        ho[i] = (ho[i - 1] + hc[i - 1]) / 2
    vert = hc > ho
    x = np.zeros(len(hc), bool)
    x[1:] = ~vert[1:] & vert[:-1]
    return x


def entrees(df: pd.DataFrame) -> dict[str, np.ndarray]:
    h, lo, c = (df[k].to_numpy(float) for k in ("high", "low", "close"))
    v = df["volume"].to_numpy(float)
    _, _, hist = macd(c)
    up, mid, low = bollinger(c)
    k, d = stochastique(h, lo, c)
    o = obv(c, v)
    e20 = ema(c, 20)
    sig = {
        "RSI": _croise_haut(rsi(c), 30.0),
        "MACD": _croise_haut(hist, 0.0),
        "MFI": _croise_haut(mfi(h, lo, c, v), 20.0),
        "OBV": _croise_haut(o, ema(o, 20)) & (c > e20),
        "STOCH": _croise_haut(k, d) & (k < 20),
        "BOLLINGER": _croise_haut(c, low),
    }
    e200 = ema(c, 200)
    tendance = (c > e200) & (e200 > np.r_[np.full(24, np.inf), e200[:-24]])
    tendance[:200] = False
    out = {}
    for nom, x in sig.items():
        x = x.copy()
        x[:200] = False
        out[nom] = x
        out[nom + "|aligné"] = x & tendance
    return out


# ------------------------------------------------------------------------------------------------ simulation
def simuler_marche(df: pd.DataFrame, entree: np.ndarray, sortie: str, debut: int) -> list[dict[str, Any]]:
    cfg = dict(SORTIES[sortie])
    de = max(0.0005, E26.ecart_abdi_ranaldo(df) / 2)
    r = replace(Regles(demi_ecart=de), **cfg)
    c = df["close"].to_numpy(float)
    if sortie == "heikin_ashi":
        ex = heikin_ashi_rouge(df)
    elif sortie == "invalidation_tendance":
        ex = c < ema(c, 50)
    else:
        ex = np.zeros(len(c), bool)
    s = SimpleNamespace(entry=entree, exit=ex, strength=np.ones(len(c)), max_bars=MAX_BARS)
    a = atr(*(df[k].to_numpy(float) for k in ("high", "low", "close")))
    ts = df.index.to_numpy(np.int64)
    out = []
    for t in simuler(df, s, r, debut=debut, atr_v=a):  # type: ignore[arg-type]
        px = t["px_entree"]
        out.append({"ts": int(ts[t["signal"]]), "ts_sortie": int(ts[t["sortie"]]), "net": float(t["net"]),
                    "raison": t["raison"],
                    "perte_stop": max(0.0, (px - t["stop_initial"]) / px) + r.frais * 2 + 2 * (de + r.glissement)})
    return out


def resumer(tr: list[dict[str, Any]]) -> dict[str, Any]:
    if not tr:
        return {"n": 0, "net_moyen": None, "t": None, "gagnantes": None}
    x = np.array([t["net"] for t in tr])
    jours = np.array([t["ts"] // 86_400_000 for t in tr])
    m, t = E26.t_groupe(x, jours)
    return {"n": len(x), "net_moyen": round(m, 5), "t": round(t, 2), "gagnantes": round(float((x > 0).mean()), 3),
            "net_median": round(float(np.median(x)), 5)}


def portefeuille(tr: list[dict[str, Any]], risque: float, capital: float = 500.0, plafond: float = 0.10,
                 frais: float = 0.0025, minimum: float = 5.0) -> dict[str, Any]:
    """Portefeuille fictif : montant = risque × capital / perte au stop, borné par le plafond d'exposition et la
    trésorerie ; ordre refusé sous le minimum (frais compris). Résultat réel des positions simulées, sans levier."""
    tr = sorted(tr, key=lambda t: t["ts"])
    cash, ouvertes, refus, faites, courbe = capital, [], 0, 0, []
    for t in tr:
        for o in [o for o in ouvertes if o["fin"] <= t["ts"]]:
            cash += o["montant"] * (1 + o["net"])
            ouvertes.remove(o)
        equity = cash + sum(o["montant"] for o in ouvertes)
        expo = sum(o["montant"] for o in ouvertes)
        m = min(risque * equity / max(t["perte_stop"], 1e-4), plafond * equity - expo, cash)
        if m < minimum * (1 + frais):
            refus += 1
            continue
        ouvertes.append({"fin": t["ts_sortie"], "montant": m, "net": t["net"]})
        cash -= m
        faites += 1
        courbe.append(equity)
    cash += sum(o["montant"] * (1 + o["net"]) for o in ouvertes)
    pic, dd = capital, 0.0
    for e in courbe + [cash]:
        pic = max(pic, e)
        dd = min(dd, e / pic - 1)
    return {"risque": risque, "positions": faites, "refusees_minimum_ou_plafond": refus,
            "final_eur": round(cash, 2), "resultat_eur": round(cash - capital, 2), "perte_max": round(dd, 4)}


def etudier(data: dict[str, pd.DataFrame], apres: int | None) -> dict[str, Any]:
    par_ind: dict[str, list[dict[str, Any]]] = {}
    par_sortie: dict[str, list[dict[str, Any]]] = {s: [] for s in SORTIES}
    for _m, df in data.items():
        ts = df.index.to_numpy(np.int64)
        debut = int(np.searchsorted(ts, apres)) if apres is not None else 0
        sig = entrees(df)
        for nom, x in sig.items():
            par_ind.setdefault(nom, []).extend(simuler_marche(df, x, "stop_2.5atr (actuel)", debut))
        commun = np.zeros(len(df), bool)
        for nom in INDICATEURS:
            commun |= sig[nom + "|aligné"]
        for s in SORTIES:
            par_sortie[s].extend(simuler_marche(df, commun, s, debut))
    return {"indicateurs": {k: resumer(v) for k, v in par_ind.items()},
            "sorties": {k: resumer(v) for k, v in par_sortie.items()},
            "budgets": [portefeuille(par_sortie["stop_2.5atr (actuel)"], b) for b in BUDGETS],
            "_brut": par_ind, "_sorties": par_sortie}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dev", required=True, help="racine des données récentes (DEV)")
    ap.add_argument("--ancien", help="racine TEST_A (2020–2024, mêmes marchés)")
    ap.add_argument("--autres", help="racine TEST_B (autres marchés)")
    ap.add_argument("--marches-autres", help="fichier texte : un marché par ligne (TEST_B)")
    ap.add_argument("--sortie", default="reports/patch27")
    a = ap.parse_args()
    t0 = time.time()
    marches = sorted(p.name for p in (Path(a.dev) / "real" / "bitvavo").iterdir() if p.is_dir())
    jeux: dict[str, tuple[dict[str, pd.DataFrame], int | None]] = {
        "DEV": (E26.charger(a.dev, marches, "1h", apres=E26.DEBUT_DEV), E26.DEBUT_DEV)}
    if a.ancien:
        jeux["TEST_A"] = (E26.charger(a.ancien, marches, "1h", avant=E26.COUPURE_A), None)
    if a.autres:
        autres = (Path(a.marches_autres).read_text().replace(",", " ").split() if a.marches_autres else
                  sorted(p.name for p in (Path(a.autres) / "real" / "bitvavo").iterdir() if p.is_dir()))
        jeux["TEST_B"] = (E26.charger(a.autres, autres, "1h"), None)
    res: dict[str, Any] = {}
    for nom, (data, apres) in jeux.items():
        if not data:
            print(nom, "aucune donnée : jeu ignoré", flush=True)
            continue
        r = etudier(data, apres)
        r["marches"] = len(data)
        res[nom] = r
        print(nom, len(data), "marchés", f"{time.time() - t0:.0f} s", flush=True)
    configs = list(res["DEV"]["indicateurs"]) + [f"sortie:{s}" for s in SORTIES]
    t_requis = -N.inv_cdf(0.025 / len(configs))         # Bonferroni bilatéral 5 %
    verdicts = []
    for c in configs:
        cle, nom = ("sorties", c[7:]) if c.startswith("sortie:") else ("indicateurs", c)
        lignes = {j: res[j][cle][nom] for j in res if nom in res[j][cle]}
        ok = all(j in lignes and (lignes[j]["net_moyen"] or -1) > 0 and (lignes[j]["t"] or 0) > t_requis
                 for j in ("TEST_A", "TEST_B"))
        verdicts.append({"configuration": c, "avantage_demontre": ok, **{j: lignes[j] for j in lignes}})
    out = {"pre_enregistrement": __doc__, "t_requis_bonferroni": round(t_requis, 2), "n_configurations": len(configs),
           "jeux": {j: {k: v for k, v in r.items() if not k.startswith("_")} for j, r in res.items()},
           "verdicts": verdicts,
           "conclusion": ("au moins une configuration présente un avantage démontré : à confirmer avant toute adoption"
                          if any(v["avantage_demontre"] for v in verdicts) else
                          "aucune configuration ne présente d'avantage démontré après frais : rien n'est proposé au moteur"),
           "duree_s": round(time.time() - t0)}
    d = RACINE / a.sortie
    d.mkdir(parents=True, exist_ok=True)
    (d / "etude_patch27.json").write_text(json.dumps(out, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    lignes_txt = [f"PATCH 27 — étude laboratoire ({out['conclusion']})", f"t requis (Bonferroni, {len(configs)} "
                  f"configurations) : {out['t_requis_bonferroni']}", ""]
    for v in verdicts:
        cells = []
        for j in res:
            x = v.get(j) or {}
            nm = x.get("net_moyen")
            cells.append(f"{j} n={x.get('n')} net={'—' if nm is None else f'{nm:+.4f}'} t={x.get('t')}")
        lignes_txt.append(f"{v['configuration']:<28} {' | '.join(cells)}{'  <- AVANTAGE' if v['avantage_demontre'] else ''}")
    lignes_txt.append("")
    for j in res:
        for b in res[j]["budgets"]:
            lignes_txt.append(f"{j} budget {b['risque']:.2%} : {b['positions']} positions, résultat {b['resultat_eur']:+.2f} € "
                              f"(perte max {b['perte_max']:.2%}, {b['refusees_minimum_ou_plafond']} refusées)")
    (d / "etude_patch27.txt").write_text("\n".join(lignes_txt) + "\n", encoding="utf-8")
    print("\n".join(lignes_txt))
    if not math.isfinite(out["t_requis_bonferroni"]):
        raise SystemExit(1)


if __name__ == "__main__":
    main()

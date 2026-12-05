#!/usr/bin/env python3
"""PATCH 16 — étude du momentum relatif (R16) sur bougies 15 min RÉELLES publiques de Bitvavo. Laboratoire uniquement.

Protocole FIGÉ AVANT CALCUL (aucun paramètre choisi sur les résultats) :
  * spécification R16 (backend/essai/momentum_relatif.py) : calib 60, signal 4, délai 1 barre, détention 4 barres,
    une décision toutes les 5 barres ; M1, M2, M3 et ABS (témoin de classement) ; politiques A (clôturer/rouvrir) et
    B (maintien si même actif premier) ;
  * TOUS les blocs consécutifs de 14 jours de l'historique disponible (pas de sélection de fenêtres) ; les trois
    fenêtres déjà consommées par R11–R16 sont marquées et exclues du verdict ;
  * trois bras : univers R11 (ADA/ETH/SOL/XRP), univers large SANS XLM, univers large AVEC XLM (attribution XLM) ;
  * coûts 0/5/10/20/35/60 pb par exécution ; capitaux fictifs 100 € et 500 € séparés ;
  * témoins : euros (0 €), achat-conservation À QUANTITÉS FIXES du bras (coût 35 pb à l'achat et à la liquidation),
    hasard apparié (mêmes instants, 20 tirages, graine fixée).
Verdict (fixé d'avance, sans XLM, 35 pb, hors fenêtres consommées) : « candidate à l'essai prospectif » seulement si
médiane des blocs > 0, ≥ 60 % des blocs > 0, ≥ 60 % des blocs au-dessus de l'achat-conservation et du hasard médian.
Sinon « non retenue ». Même une candidate n'est PAS une stratégie rentable : essai papier isolé uniquement.

  python scripts/etude_momentum_relatif.py --out reports/etude_momentum_relatif.json
  python scripts/etude_momentum_relatif.py --synthetique --out /tmp/x.json     # contrôle du programme seulement
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

os.environ.setdefault("NELYQOR_ROLE", "lab")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

from backend.core.config import ROOT  # noqa: E402
from backend.essai.momentum_relatif import (  # noqa: E402
    FACTEUR,
    METHODES,
    Protocole,
    choisir,
    hasard_apparie,
    log_rendements,
    scores_a,
    simuler,
)
from backend.essai.temoins import achat_conservation_quantites_fixes  # noqa: E402

Q = 900_000
J = 86_400_000
BLOC_J = 14
COUTS = (0.0, 0.0005, 0.001, 0.002, 0.0035, 0.006)
CAPITAUX = (100.0, 500.0)
BASE = ("ADA-EUR", "ETH-EUR", "SOL-EUR", "XRP-EUR")
LARGE = BASE + ("DOGE-EUR", "LTC-EUR", "DOT-EUR", "LINK-EUR", "AVAX-EUR", "NEAR-EUR", "BCH-EUR", "TRX-EUR")
BRAS = {"base_r11": BASE, "large_sans_xlm": LARGE, "large_avec_xlm": LARGE + ("XLM-EUR",)}
# fenêtres de R11–R16 (départ + 2 j), déjà consultées : exclues du verdict
CONSOMMEES = ("2025-11-10", "2026-08-07", "2026-09-11")
TIRAGES = 20


def charger(root: str, marches: list[str]) -> dict[str, pd.Series]:
    from backend.data.store import CandleStore
    st, out = CandleStore(root), {}
    for m in marches:
        try:
            df = st.load_real(m, "15m")
        except Exception:  # noqa: BLE001, S112 — absent : signalé dans le rapport
            continue
        if len(df):
            s = df["close"].astype(float)
            s = s[~s.index.duplicated(keep=False)]          # doublons contradictoires ou non : rejet des deux
            out[m] = s
    return out


def synthetique(marches: list[str], n: int = 12_000) -> dict[str, pd.Series]:
    rng = np.random.default_rng(13)
    f = rng.normal(0, 0.003, n)
    idx = (np.arange(n, dtype="int64") * Q + 1_740_000_000_000 // Q * Q)
    out = {FACTEUR: pd.Series(50_000 * np.exp(np.cumsum(f)), index=idx)}
    for i, m in enumerate(marches):
        out[m] = pd.Series(10 * np.exp(np.cumsum((0.5 + 0.1 * i) * f + rng.normal(0, 0.004, n))), index=idx)
    return out


def grille(series: dict[str, pd.Series], marches: tuple[str, ...]) -> pd.DataFrame:
    cols = [FACTEUR] + [m for m in marches if m in series]
    debut = max(int(series[FACTEUR].index.min()), min(int(series[m].index.min()) for m in cols))
    fin = int(series[FACTEUR].index.max())
    idx = np.arange(debut // Q * Q, fin + 1, Q, dtype="int64")
    return pd.DataFrame({m: series[m].reindex(idx) for m in cols}, index=idx)   # trou = NaN, jamais imputé


class Choix:
    """Choix mémorisés par instant (le score ne dépend ni du coût ni de la politique)."""

    def __init__(self, lr: pd.DataFrame, p: Protocole, methode: str, cache: dict[int, pd.DataFrame]) -> None:
        self.lr, self.p, self.m, self.cache, self.memo = lr, p, methode, cache, {}

    def get(self, k: int, defaut: Any = None) -> str | None:
        if k not in self.memo:
            if k not in self.cache:
                self.cache[k] = scores_a(self.lr, k, self.p)
            self.memo[k] = choisir(self.cache[k], self.m)
        return self.memo[k]


def jour(ts: int) -> str:
    return time.strftime("%Y-%m-%d", time.gmtime(ts / 1000))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=os.environ.get("NELYQOR_MARKET_DATA", str(ROOT / "data" / "market")))
    ap.add_argument("--out", required=True)
    ap.add_argument("--synthetique", action="store_true")
    a = ap.parse_args()
    t0 = time.time()
    tous = sorted({FACTEUR, *BRAS["large_avec_xlm"]})
    series = synthetique([m for m in tous if m != FACTEUR]) if a.synthetique else charger(a.root, tous)
    rep: dict[str, Any] = {"protocole": {"bloc_jours": BLOC_J, "couts_pb": [c * 1e4 for c in COUTS],
                                         "capitaux": CAPITAUX, "bras": BRAS, "consommees": CONSOMMEES,
                                         "tirages_hasard": TIRAGES, **Protocole().__dict__},
                           "synthetique": a.synthetique, "donnees": {m: int(len(s)) for m, s in series.items()},
                           "absents": [m for m in tous if m not in series], "bras": {}}
    if FACTEUR not in series:
        rep["erreur"] = "facteur BTC-EUR 15 min absent"
        Path(a.out).write_text(json.dumps(rep, indent=1, ensure_ascii=False))
        print(rep["erreur"])
        return 1
    for nom_bras, marches in BRAS.items():
        c = grille(series, marches)
        lr = log_rendements(c)
        nb = len(c) // (BLOC_J * 96)
        cache: dict[int, pd.DataFrame] = {}
        lignes: list[dict[str, Any]] = []
        for b in range(nb):
            d0, d1 = b * BLOC_J * 96, (b + 1) * BLOC_J * 96
            debut_j = jour(int(c.index[d0]))
            consommee = any(abs(pd.Timestamp(debut_j) - pd.Timestamp(x)).days < BLOC_J for x in CONSOMMEES)
            bloc = c.iloc[d0:d1]
            couverture = float(np.isfinite(bloc.to_numpy(float)).mean())
            bh: dict[float, float] = {}
            for cap in CAPITAUX:
                v = achat_conservation_quantites_fixes(bloc.drop(columns=[FACTEUR]), capital=cap, frais=0.0035)
                bh[cap] = float(v.iloc[-1] - cap) if len(v) and np.isfinite(v.iloc[-1]) else float("nan")
            for m in METHODES:
                ch = Choix(lr, Protocole(), m, cache)
                for pol in ("A", "B"):
                    p = Protocole(politique=pol)
                    for cout in COUTS:
                        for cap in CAPITAUX:
                            r = simuler(c, m, cout, cap, p, debut=d0, fin=d1, choix_impose=ch)  # type: ignore[arg-type]
                            ligne = {"bloc": b, "debut": debut_j, "consommee": consommee, "couverture": couverture,
                                     "politique": pol, "bh_eur": bh[cap], **r.resume()}
                            if m == "M1" and pol == "A" and cout == 0.0035:
                                ligne["hasard"] = hasard_apparie(c, r, cout, cap, p, tirages=TIRAGES,
                                                                 debut=d0, fin=d1)
                            lignes.append(ligne)
        rep["bras"][nom_bras] = {"blocs": nb, "marches": list(c.columns), "lignes": lignes,
                                 "synthese": synthese(lignes)}
        print(f"{nom_bras}: {nb} blocs, {len(lignes)} lignes, {time.time() - t0:.0f} s", flush=True)
    # attribution XLM : même méthode/politique/coût/capital/bloc, avec moins sans
    av, sv = rep["bras"].get("large_avec_xlm"), rep["bras"].get("large_sans_xlm")
    if av and sv:
        cle = ("bloc", "methode", "politique", "cout_pb", "capital")
        s_idx = {tuple(x[k] for k in cle): x["resultat_eur"] for x in sv["lignes"]}
        diff = [x["resultat_eur"] - s_idx[t] for x in av["lignes"]
                if (t := tuple(x[k] for k in cle)) in s_idx and x["methode"] == "M1" and x["cout_pb"] == 35.0
                and x["capital"] == 100.0 and x["politique"] == "A"]
        rep["attribution_xlm_M1_A_35pb_100eur"] = {"somme": float(np.sum(diff)) if diff else None,
                                                   "blocs_ou_xlm_change": int(np.sum(np.abs(diff) > 1e-9))}
    rep["verdict"] = verdict(rep)
    rep["duree_s"] = round(time.time() - t0, 1)
    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    Path(a.out).write_text(json.dumps(rep, indent=1, ensure_ascii=False, default=float))
    for nom_bras, v in rep["bras"].items():                 # synthèse lisible dans le journal CI (hors artefact)
        for s in v["synthese"]:
            if s["capital"] == 100.0 and s["cout_pb"] in (0.0, 5.0, 35.0, 60.0):
                print(f"SYNTH {nom_bras} {s['methode']}/{s['politique']} {s['cout_pb']:g}pb n={s['blocs']} "
                      f"med={s['mediane_eur']:+.2f} moy={s['moyenne_eur']:+.2f} pos={s['part_blocs_positifs']:.2f} "
                      f">bh={s['part_blocs_au_dessus_bh']:.2f} >hasard={s['part_blocs_au_dessus_hasard']} "
                      f"achats={s['achats_moyens']:.0f} pire={s['pire_bloc_eur']:+.2f}")
    print(json.dumps({"verdict": rep["verdict"], "attribution_xlm": rep.get("attribution_xlm_M1_A_35pb_100eur")},
                     indent=1, ensure_ascii=False))
    return 0


def synthese(lignes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    df = pd.DataFrame([x for x in lignes if not x["consommee"] and x["couverture"] >= 0.95])
    out: list[dict[str, Any]] = []
    if not len(df):
        return out
    for (m, pol, cout, cap), g in df.groupby(["methode", "politique", "cout_pb", "capital"]):
        r = g["resultat_eur"].to_numpy(float)
        bh = g["bh_eur"].to_numpy(float)
        h = [x["mediane"] for x in g.get("hasard", pd.Series(dtype=object)).dropna()] if "hasard" in g else []
        out.append({"methode": m, "politique": pol, "cout_pb": cout, "capital": cap, "blocs": int(len(r)),
                    "mediane_eur": float(np.median(r)), "moyenne_eur": float(np.mean(r)),
                    "part_blocs_positifs": float(np.mean(r > 0)),
                    "part_blocs_au_dessus_bh": float(np.mean(r > bh)),
                    "part_blocs_au_dessus_hasard": (float(np.mean(r > np.array(h))) if len(h) == len(r) and h
                                                    else None),
                    "achats_moyens": float(g["achats"].mean()), "pire_bloc_eur": float(r.min()),
                    "baisse_max_mediane": float(g["baisse_max"].median())})
    return out


def verdict(rep: dict[str, Any]) -> dict[str, str]:
    out: dict[str, str] = {}
    sv = rep["bras"].get("large_sans_xlm") or {}
    for s in sv.get("synthese", []):
        if s["cout_pb"] != 35.0 or s["capital"] != 100.0:
            continue
        ok = (s["mediane_eur"] > 0 and s["part_blocs_positifs"] >= 0.6 and s["part_blocs_au_dessus_bh"] >= 0.6
              and (s["part_blocs_au_dessus_hasard"] is None or s["part_blocs_au_dessus_hasard"] >= 0.6))
        out[f"{s['methode']}/{s['politique']}"] = ("candidate à l'essai prospectif (PAS une preuve de rentabilité)"
                                                  if ok else "non retenue")
    if rep.get("synthetique"):
        out = {k: "contrôle synthétique : AUCUNE valeur probante" for k in out}
    return out


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
"""PATCH 16 — étude du momentum relatif SÉLECTIF multi-horizons (MS) sur bougies 15 min RÉELLES publiques de Bitvavo.
Laboratoire uniquement : aucun ordre, aucune clé, aucune base de production.

Question posée (consigne du propriétaire) : MS choisit-il MIEUX qu'une sélection au hasard, AVANT frais ?
Protocole FIGÉ AVANT CALCUL :
  * historique coupé en deux dans le temps : CALIBRATION (première moitié) puis VALIDATION (seconde moitié) ;
  * grille de 12 variantes (seuil d'entrée 0,5/1/1,5 × horizons {1 h, 4 h, 12 h, 24 h} ou {4 h, 12 h, 24 h} ×
    détention max 24 h/48 h) ; UNE variante choisie sur la calibration seulement (avantage brut moyen sur l'univers,
    ≥ 30 transactions) ; les 12 variantes sont aussi publiées sur la validation (transparence, pas de choix a posteriori) ;
  * témoin principal : HASARD APPARIÉ (mêmes instants d'entrée et de sortie, actif tiré parmi les actifs disponibles,
    1000 tirages, graine fixe) ; avantage = rendement brut moyen par transaction − moyenne de l'univers aux mêmes dates ;
  * références expérimentales conservées : M1 et M2 (R16, politique A, 0 pb, 100 €) sur la même validation ;
  * bras : univers large SANS XLM (verdict), AVEC XLM (attribution), univers R11.
Verdict (fixé d'avance, bras sans XLM, validation) : « avantage de sélection démontré avant frais » seulement si
≥ 30 transactions, avantage moyen > 0, p(hasard ≥ MS) < 0,05 et ≥ 55 % des blocs de 14 jours (≥ 3 transactions)
d'avantage positif. Le résultat NET (10/20/35 pb par exécution) est rapporté séparément ; un avantage brut n'est
PAS une rentabilité.

  python scripts/etude_momentum_selectif.py --out reports/etude_momentum_selectif.json
  python scripts/etude_momentum_selectif.py --synthetique --out /tmp/x.json     # contrôle du programme seulement
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from itertools import product
from pathlib import Path
from typing import Any

os.environ.setdefault("NELYQOR_ROLE", "lab")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

from backend.core.config import ROOT  # noqa: E402
from backend.essai import momentum_relatif as r16  # noqa: E402
from backend.essai.momentum_selectif import (  # noqa: E402
    ParamsMS,
    Transaction,
    hasard_apparie,
    moyenne_univers,
    scores_tous,
    simuler,
)

sys.path.insert(0, str(Path(__file__).resolve().parent))
from etude_momentum_relatif import BRAS, CONSOMMEES, FACTEUR, charger, grille, synthetique  # noqa: E402

BLOC = 14 * 96
COUTS = (0.0, 0.001, 0.002, 0.0035)
TIRAGES = 1000
MIN_TX = 30


def variantes() -> dict[str, ParamsMS]:
    out = {}
    for seuil, hz, dmax in product((0.5, 1.0, 1.5), ((4, 16, 48, 96), (16, 48, 96)), (96, 192)):
        nom = f"s{seuil:g}_h{'-'.join(str(h) for h in hz)}_d{dmax}"
        out[nom] = ParamsMS(horizons=hz, seuil_entree=seuil, accord_entree=len(hz) - 1,
                            accord_maintien=(len(hz) + 1) // 2, detention_max=dmax)
    return out


def mesures(c: pd.DataFrame, tx: list[Transaction], tirages: int = TIRAGES) -> dict[str, Any]:
    if not tx:
        return {"transactions": 0}
    brut = np.array([t.brut_log for t in tx])
    univ = moyenne_univers(c, tx)
    av = brut - univ
    h = hasard_apparie(c, tx, tirages=tirages)
    p = float((1 + np.sum(h >= brut.mean())) / (1 + len(h)))
    blocs: dict[int, list[float]] = {}
    for t, a in zip(tx, av, strict=True):
        blocs.setdefault(t.entree // BLOC, []).append(float(a))
    pleins = [np.mean(v) for v in blocs.values() if len(v) >= 3]
    net = {f"{c_ * 1e4:g}pb": float(np.mean(np.expm1(brut + 2 * np.log1p(-c_)))) for c_ in COUTS}
    duree_h = np.array([(t.sortie - t.entree) / 4 for t in tx])
    motifs: dict[str, int] = {}
    for t in tx:
        motifs[t.motif] = motifs.get(t.motif, 0) + 1
    se = float(av.std(ddof=1) / np.sqrt(len(av))) if len(av) > 1 else float("nan")
    return {"transactions": len(tx), "brut_moyen_pct": float(np.mean(np.expm1(brut)) * 100),
            "univers_moyen_pct": float(np.nanmean(np.expm1(univ)) * 100),
            "avantage_moyen_log": float(np.nanmean(av)), "t_avantage": float(np.nanmean(av) / se) if se > 0 else None,
            "p_hasard": p, "hasard_mediane_log": float(np.median(h)), "ms_moyen_log": float(brut.mean()),
            "blocs_3tx": len(pleins), "part_blocs_avantage_positif": float(np.mean(np.array(pleins) > 0))
            if pleins else None, "net_moyen_par_transaction": net, "detention_mediane_h": float(np.median(duree_h)),
            "transactions_par_14j": None, "motifs_sortie": motifs}


def reference_r16(c: pd.DataFrame, debut: int, fin: int) -> dict[str, Any]:
    out = {}
    for m in ("M1", "M2"):
        r = r16.simuler(c, m, 0.0, 100.0, r16.Protocole(), debut=debut, fin=fin)
        out[m] = r.resume()
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=os.environ.get("NELYQOR_MARKET_DATA", str(ROOT / "data" / "market")))
    ap.add_argument("--out", required=True)
    ap.add_argument("--synthetique", action="store_true")
    a = ap.parse_args()
    t0 = time.time()
    tous = sorted({FACTEUR, *BRAS["large_avec_xlm"]})
    series = synthetique([m for m in tous if m != FACTEUR]) if a.synthetique else charger(a.root, tous)
    rep: dict[str, Any] = {"protocole": {"bloc_barres": BLOC, "couts": COUTS, "tirages": TIRAGES, "min_tx": MIN_TX,
                                         "variantes": {k: v.__dict__ for k, v in variantes().items()},
                                         "consommees": CONSOMMEES},
                           "synthetique": a.synthetique, "donnees": {m: int(len(s)) for m, s in series.items()},
                           "bras": {}}
    if FACTEUR not in series:
        rep["erreur"] = "facteur BTC-EUR 15 min absent"
        Path(a.out).write_text(json.dumps(rep, indent=1, ensure_ascii=False))
        print(rep["erreur"])
        return 1
    for nom_bras, marches in BRAS.items():
        cr16 = grille(series, marches)                      # avec le facteur BTC (références M1/M2)
        c = cr16.drop(columns=[FACTEUR])                    # MS : univers sans le facteur
        milieu = len(c) // 2
        logp = np.log(c.to_numpy(float))
        res: dict[str, Any] = {"barres": len(c), "milieu": milieu, "marches": list(c.columns), "calibration": {},
                               "validation": {}}
        cache: dict[tuple[int, ...], Any] = {}
        for nom, p in variantes().items():
            cle = (*p.horizons, p.fenetre_vol)
            if cle not in cache:
                cache[cle] = scores_tous(logp, p)
            tx_c = simuler(c, p, 0, milieu, pre=cache[cle])
            tx_v = simuler(c, p, milieu, len(c), pre=cache[cle])
            res["calibration"][nom] = mesures(c, tx_c, tirages=200)
            mv = mesures(c, tx_v)
            if mv["transactions"]:
                mv["transactions_par_14j"] = mv["transactions"] / ((len(c) - milieu) / BLOC)
            res["validation"][nom] = mv
        eligibles = {k: v for k, v in res["calibration"].items() if v["transactions"] >= MIN_TX}
        choisie = max(eligibles, key=lambda k: (eligibles[k]["avantage_moyen_log"], k)) if eligibles else None
        res["variante_choisie_sur_calibration"] = choisie
        res["references_validation"] = reference_r16(cr16, milieu, len(cr16))
        rep["bras"][nom_bras] = res
        print(f"{nom_bras}: {len(c)} barres, choisie={choisie}, {time.time() - t0:.0f} s", flush=True)
        for nom, v in res["validation"].items():
            if v["transactions"]:
                print(f"SYNTH {nom_bras} {nom}{' *' if nom == choisie else ''} tx={v['transactions']} "
                      f"brut={v['brut_moyen_pct']:+.3f}% univ={v['univers_moyen_pct']:+.3f}% "
                      f"av={v['avantage_moyen_log'] * 100:+.3f}% t={v['t_avantage'] or 0:+.2f} p={v['p_hasard']:.3f} "
                      f"blocs+={v['part_blocs_avantage_positif']} net35={v['net_moyen_par_transaction']['35pb'] * 100:+.3f}% "
                      f"tx14j={v['transactions_par_14j']:.1f} det={v['detention_mediane_h']:.1f}h", flush=True)
        for m, r in res["references_validation"].items():
            print(f"SYNTH {nom_bras} REF {m} 0pb 100EUR {json.dumps(r, default=float)}", flush=True)
    rep["verdict"] = verdict(rep)
    rep["duree_s"] = round(time.time() - t0, 1)
    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    Path(a.out).write_text(json.dumps(rep, indent=1, ensure_ascii=False, default=float))
    print(json.dumps({"verdict": rep["verdict"]}, indent=1, ensure_ascii=False, default=float))
    return 0


def verdict(rep: dict[str, Any]) -> dict[str, Any]:
    b = rep["bras"].get("large_sans_xlm") or {}
    k = b.get("variante_choisie_sur_calibration")
    if not k:
        return {"statut": "non démontré", "raison": "aucune variante avec ≥ 30 transactions en calibration"}
    v = b["validation"][k]
    conds = {"transactions_>=30": v["transactions"] >= MIN_TX,
             "avantage_moyen_>0": v.get("avantage_moyen_log", -1) > 0,
             "p_hasard_<0.05": v.get("p_hasard", 1) < 0.05,
             "blocs_positifs_>=55%": (v.get("part_blocs_avantage_positif") or 0) >= 0.55}
    ok = all(conds.values())
    return {"variante": k, "conditions": conds,
            "statut": "avantage de sélection démontré avant frais (à confirmer en essai papier isolé)" if ok
            else "avantage de sélection NON démontré avant frais",
            "net_moyen_par_transaction": v.get("net_moyen_par_transaction"),
            "rappel": "un avantage brut n'est pas une rentabilité ; aucune activation, aucun déploiement"}


if __name__ == "__main__":
    raise SystemExit(main())

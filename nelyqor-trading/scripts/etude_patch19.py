#!/usr/bin/env python3
"""PATCH 19 — étude sur bougies 1 h RÉELLES de Bitvavo (API publique, aucune clé, aucun ordre) :

A. Sécurisation des bénéfices : règle actuelle du moteur (stop fixe à 2,5 ATR, jamais relevé) comparée à
   - un stop suiveur sans seuil (« suiveur », variante existante du laboratoire) ;
   - un stop suiveur ACTIVÉ seulement après un gain latent suffisant (« suiveur_active ») ;
   - la sécurisation du prix de revient frais compris (« securise ») ;
   - les deux (« securise_suiveur »).
   Aucun Take Profit fixe n'est testé. Tous les résultats sont NETS : frais taker à l'achat et à la vente, demi-écart et
   glissement à chaque ordre (backend/strategies/cycle.py, mêmes règles que le moteur).
   Protocole HORS ÉCHANTILLON : les paramètres sont choisis sur la période de calibration (60 % les plus anciens) et
   jugés UNIQUEMENT sur la période de validation (40 % les plus récents). Comparaison APPARIÉE signal par signal, intervalle
   de confiance par bootstrap groupé par marché. « Vente prématurée » : la variante sort plus tôt que la règle actuelle
   ET la règle actuelle aurait fait mieux sur ce signal.
B. Qualité des entrées : pour chaque signal, l'estimation que le moteur aurait faite AVANT l'achat (cycles terminés du
   même marché et de la même stratégie : espérance, t, objectif 75e centile) ; résultats réels regroupés selon le rapport
   espérance / distance au stop. Information : aucune règle n'est modifiée par ce programme.

  python scripts/download_candles.py --interval 1h --days 730 --markets BTC-EUR,...
  python scripts/etude_patch19.py --out ../etude_patch19.json
  python scripts/etude_patch19.py --synthetique        # contrôle du programme seulement (AUCUNE valeur probante)
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from dataclasses import replace
from pathlib import Path
from typing import Any

os.environ.setdefault("NELYQOR_ROLE", "lab")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

from backend.core.config import ROOT, load_strategy_params  # noqa: E402
from backend.features.indicators import atr  # noqa: E402
from backend.strategies.base import build_strategies  # noqa: E402
from backend.strategies.cycle import Regles, simuler  # noqa: E402

MARCHES = ("BTC-EUR,ETH-EUR,SOL-EUR,XRP-EUR,ADA-EUR,DOGE-EUR,LTC-EUR,DOT-EUR,LINK-EUR,AVAX-EUR,NEAR-EUR,BCH-EUR,"
           "TRX-EUR,XLM-EUR,ATOM-EUR,UNI-EUR,AAVE-EUR,SHIB-EUR,ETC-EUR,HBAR-EUR,ALGO-EUR,FIL-EUR,INJ-EUR,TAO-EUR")
PART_CALIBRATION = 0.6


def variantes() -> dict[str, dict[str, Any]]:
    v: dict[str, dict[str, Any]] = {"standard": {"sortie": "standard"}, "suiveur_3atr": {"sortie": "suiveur"}}
    for k in (2.0, 3.0, 4.0):
        for act in (1.0, 2.0, 3.0):
            v[f"suiveur_active_{k:g}atr_des_{act:g}atr"] = {"sortie": "suiveur_active", "suiveur_atr": k,
                                                           "activation_atr": act}
    for s in (1.0, 1.5, 2.0, 3.0):
        v[f"securise_des_{s:g}atr"] = {"sortie": "securise", "securisation_atr": s}
    for s, k, act in ((1.5, 3.0, 2.0), (2.0, 3.0, 3.0), (1.5, 4.0, 3.0), (2.0, 4.0, 2.0)):
        v[f"securise_{s:g}atr_suiveur_{k:g}atr_des_{act:g}atr"] = {"sortie": "securise_suiveur", "securisation_atr": s,
                                                                    "suiveur_atr": k, "activation_atr": act}
    return v


def charger(root: str, markets: list[str]) -> dict[str, pd.DataFrame]:
    from backend.data.store import CandleStore
    st = CandleStore(root)
    out = {}
    for m in markets:
        try:
            df = st.load_real(m, "1h")
        except Exception:  # noqa: BLE001,S112 — marché absent : signalé dans le rapport (liste des marchés)
            continue
        if len(df) >= 2000:
            out[m] = df
    return out


def synthetique(markets: list[str]) -> dict[str, pd.DataFrame]:
    from backend.research.synthetic import synthetic_universe
    return synthetic_universe(markets[:6], 6000, seed=19)


def plus_haut_favorable(df: pd.DataFrame, c: dict[str, Any]) -> float:
    """Gain latent maximal NET (frais de sortie compris) atteint entre l'entrée et la sortie, au plus haut des bougies."""
    h = df["high"].to_numpy(float)[c["entree"]:c["sortie"] + 1]
    return float(h.max() / c["px_entree"] - 1) if len(h) else 0.0


def bootstrap_groupe(diffs: dict[str, list[float]], n: int = 2000, seed: int = 0) -> tuple[float, float] | None:
    groupes = [np.asarray(v) for v in diffs.values() if v]
    if len(groupes) < 3:
        return None
    rng = np.random.default_rng(seed)
    moy = []
    for _ in range(n):
        tir = [groupes[i] for i in rng.integers(0, len(groupes), len(groupes))]
        x = np.concatenate(tir)
        moy.append(float(x.mean()))
    return float(np.quantile(moy, 0.05)), float(np.quantile(moy, 0.95))


def resume_cycles(nets: list[float]) -> dict[str, Any]:
    x = np.asarray(nets, dtype=float)
    if not len(x):
        return {"n": 0}
    return {"n": int(len(x)), "moyenne_nette": float(x.mean()), "mediane_nette": float(np.median(x)),
            "part_gagnante": float((x > 0).mean()), "somme_nette": float(x.sum()),
            "t": float(x.mean() / (x.std(ddof=1) / np.sqrt(len(x)))) if len(x) > 2 and x.std(ddof=1) > 0 else None}


def comparer(base: dict[tuple[str, str], list[dict[str, Any]]], var: dict[tuple[str, str], list[dict[str, Any]]],
             bornes: dict[str, int], periode: str) -> dict[str, Any]:
    """Comparaison APPARIÉE par signal (même marché, même stratégie, même bougie de signal) sur la période demandée."""
    diffs: dict[str, list[float]] = {}
    nets: list[float] = []
    prem, plus_tot = 0, 0
    perte_prem: list[float] = []
    for cle, cyc in var.items():
        lim = bornes[cle[0]]
        b = {x["signal"]: x for x in base.get(cle, [])}
        for x in cyc:
            if (x["signal"] < lim) != (periode == "calibration"):
                continue
            nets.append(x["net"])
            y = b.get(x["signal"])
            if y is None:
                continue
            diffs.setdefault(cle[0], []).append(x["net"] - y["net"])
            if x["sortie"] < y["sortie"]:
                plus_tot += 1
                if y["net"] > x["net"]:
                    prem += 1
                    perte_prem.append(y["net"] - x["net"])
    d = np.concatenate([np.asarray(v) for v in diffs.values()]) if diffs else np.asarray([])
    return {**resume_cycles(nets), "signaux_apparies": int(len(d)),
            "ecart_moyen_apparie": float(d.mean()) if len(d) else None,
            "ic90_ecart_bootstrap_marches": bootstrap_groupe(diffs),
            "sorties_plus_tot": plus_tot, "ventes_prematurees": prem,
            "part_ventes_prematurees": prem / plus_tot if plus_tot else None,
            "manque_a_gagner_moyen_si_prematuree": float(np.mean(perte_prem)) if perte_prem else None}


def qualite_entrees(df: pd.DataFrame, cycles: list[dict[str, Any]], a: np.ndarray) -> list[dict[str, Any]]:
    """Pour chaque cycle : estimation disponible AVANT l'achat (cycles terminés avant le signal)."""
    out = []
    for k, x in enumerate(cycles):
        passes = np.asarray([y["net"] for y in cycles[:k] if y["sortie"] <= x["signal"]], dtype=float)
        if len(passes) < 20:
            continue
        m, sd = float(passes.mean()), float(passes.std(ddof=1))
        t = m / (sd / np.sqrt(len(passes))) if sd > 0 else 0.0
        dist = (x["px_entree"] - x["stop_initial"]) / x["px_entree"]
        out.append({"t": t, "esperance": m, "q75": float(np.quantile(passes, 0.75)), "distance_stop": float(dist),
                    "rapport_esperance_stop": m / dist if dist > 0 else None, "net": x["net"], "signal": x["signal"]})
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--markets", default=MARCHES)
    ap.add_argument("--root", default=os.environ.get("NELYQOR_MARKET_DATA", str(ROOT / "data" / "market")))
    ap.add_argument("--out", default="etude_patch19.json")
    ap.add_argument("--synthetique", action="store_true")
    a = ap.parse_args()
    t0 = time.time()
    marches = a.markets.split(",")
    data = synthetique(marches) if a.synthetique else charger(a.root, marches)
    strategies = build_strategies(load_strategy_params())
    base_regles = Regles(demi_ecart=0.001)        # écart moyen des marchés liquides (prudent) ; glissement 10 pb
    vs = variantes()
    res: dict[str, dict[tuple[str, str], list[dict[str, Any]]]] = {k: {} for k in vs}
    bornes: dict[str, int] = {}
    entrees: list[dict[str, Any]] = []
    mfe: list[dict[str, Any]] = []
    for mk, df in data.items():
        bornes[mk] = int(len(df) * PART_CALIBRATION)
        a_v = atr(df["high"].to_numpy(float), df["low"].to_numpy(float), df["close"].to_numpy(float))
        for s in strategies:
            sig = s.signals(df)
            for nom, opt in vs.items():
                cyc = simuler(df, sig, replace(base_regles, **opt), atr_v=a_v)
                res[nom][(mk, s.name)] = cyc
            std = res["standard"][(mk, s.name)]
            for e in qualite_entrees(df, std, a_v):
                entrees.append({**e, "marche": mk, "strategie": s.name, "validation": e["signal"] >= bornes[mk]})
            for x in std:
                if x["signal"] >= bornes[mk]:
                    mfe.append({"mfe_brut": plus_haut_favorable(df, x), "net": x["net"], "raison": x["raison"]})
    rapport: dict[str, Any] = {
        "version": "etude-patch19-1", "genere_ms": int(time.time() * 1000),
        "source": ("SYNTHÉTIQUE — contrôle du programme, AUCUNE valeur probante" if a.synthetique
                   else "RÉEL — API publique Bitvavo (bougies 1 h), aucune donnée reconstituée"),
        "marches": {m: [int(d.index[0]), int(d.index[-1]), len(d)] for m, d in data.items()},
        "strategies": [s.name for s in strategies], "regles": base_regles.__dict__,
        "protocole": __doc__, "variantes": {}}
    for nom in vs:
        rapport["variantes"][nom] = {"parametres": vs[nom],
                                     "calibration": comparer(res["standard"], res[nom], bornes, "calibration"),
                                     "validation": comparer(res["standard"], res[nom], bornes, "validation")}
    # Sélection sur la calibration SEULEMENT : meilleur écart apparié moyen, IC 90 % strictement positif exigé
    cand = [(v["calibration"]["ecart_moyen_apparie"] or -1, k) for k, v in rapport["variantes"].items()
            if k != "standard" and (v["calibration"]["ic90_ecart_bootstrap_marches"] or (-1, -1))[0] > 0]
    choix = max(cand)[1] if cand else None
    rapport["selection_calibration"] = choix
    if choix:
        val = rapport["variantes"][choix]["validation"]
        ic = val["ic90_ecart_bootstrap_marches"]
        rapport["verdict_validation"] = (
            "AMÉLIORATION CONFIRMÉE hors échantillon" if ic and ic[0] > 0 else
            "NON confirmée hors échantillon (intervalle de confiance contenant 0 ou négatif)")
    else:
        rapport["verdict_validation"] = "aucune variante meilleure que la règle actuelle sur la calibration"
    # Diagnostic : gains latents rendus par la règle actuelle (positions passées au-dessus de leur objectif)
    if mfe:
        m = np.asarray([x["mfe_brut"] for x in mfe])
        n = np.asarray([x["net"] for x in mfe])
        rapport["gains_rendus_regle_actuelle"] = {
            "cycles_validation": int(len(m)),
            "part_ayant_atteint_plus_3pct": float((m >= 0.03).mean()),
            "part_ayant_atteint_plus_3pct_puis_cloture_perdante": float(((m >= 0.03) & (n <= 0)).mean()),
            "part_ayant_atteint_plus_5pct_puis_cloture_perdante": float(((m >= 0.05) & (n <= 0)).mean()),
            "gain_latent_maximal_median": float(np.median(m)), "net_median": float(np.median(n))}
    # B. qualité des entrées (période de validation, entrées que le moteur aurait jugées démontrées : t ≥ 2)
    acc = [e for e in entrees if e["validation"] and e["esperance"] > 0 and e["t"] >= 2.0
           and e["rapport_esperance_stop"] is not None]
    groupes = {}
    if acc:
        r = np.asarray([e["rapport_esperance_stop"] for e in acc])
        bornes_q = np.quantile(r, [0, 0.25, 0.5, 0.75, 1.0])
        for i in range(4):
            sel = [e["net"] for e, x in zip(acc, r, strict=True)
                   if bornes_q[i] <= x and (x < bornes_q[i + 1] or (i == 3 and x <= bornes_q[i + 1]))]
            groupes[f"quartile_{i + 1} ({bornes_q[i]:.3f}–{bornes_q[i + 1]:.3f})"] = resume_cycles(sel)
    rapport["qualite_entrees"] = {
        "note": "entrées que le moteur aurait jugées démontrées (espérance > 0, t ≥ 2) ; résultat RÉEL du cycle suivant",
        "entrees_validation": len(acc), "par_quartile_du_rapport_esperance_sur_stop": groupes,
        "toutes": resume_cycles([e["net"] for e in acc])}
    rapport["duree_s"] = round(time.time() - t0, 1)
    Path(a.out).write_text(json.dumps(rapport, ensure_ascii=False, indent=1, default=str))
    print(resume(rapport))
    return 0


def _p(x: Any) -> str:
    return "—" if x is None else f"{x:+.3%}"


def resume(r: dict[str, Any]) -> str:
    li = [f"# Étude PATCH 19 — {r['source']}", f"{len(r['marches'])} marchés, {len(r['strategies'])} stratégies", "",
          "| Variante | Cal. écart apparié | Val. moyenne nette | Val. écart apparié | IC 90 % | Ventes prématurées |",
          "|---|---|---|---|---|---|"]
    for k, v in r["variantes"].items():
        c, w = v["calibration"], v["validation"]
        ic = w.get("ic90_ecart_bootstrap_marches")
        li.append(f"| {k} | {_p(c.get('ecart_moyen_apparie'))} | {_p(w.get('moyenne_nette'))} (n={w.get('n')}) | "
                  f"{_p(w.get('ecart_moyen_apparie'))} | {'—' if not ic else f'{ic[0]:+.3%} … {ic[1]:+.3%}'} | "
                  f"{w.get('ventes_prematurees')}/{w.get('sorties_plus_tot')} |")
    li += ["", f"Sélection (calibration) : {r['selection_calibration']} — {r['verdict_validation']}", "",
           f"Gains rendus (règle actuelle) : {json.dumps(r.get('gains_rendus_regle_actuelle'), ensure_ascii=False)}",
           "", "Qualité des entrées (validation) :"]
    for k, v in r["qualite_entrees"]["par_quartile_du_rapport_esperance_sur_stop"].items():
        li.append(f"- {k} : n={v.get('n')} moyenne {_p(v.get('moyenne_nette'))} gagnantes "
                  f"{'—' if v.get('part_gagnante') is None else f'{v['part_gagnante']:.0%}'}")
    li.append(f"\nDurée {r['duree_s']} s")
    return "\n".join(li)


if __name__ == "__main__":
    raise SystemExit(main())

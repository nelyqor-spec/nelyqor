#!/usr/bin/env python3
"""PATCH 15 (contre-expertise) — programme de recherche reproductible.

Compare, dans une comptabilité de PORTEFEUILLE (100 € et 500 €), les stratégies d'origine (ancien moteur), le filtre
statistique du PATCH 15 actuel, les 9 stratégies par horizon, de nouvelles familles issues de la littérature
(momentum temporel, rotation / momentum transversal, conditionnement au régime de Bitcoin), des variantes de revente,
l'ordre limité (faiseur) et quatre modèles d'apprentissage automatique, contre l'achat-conservation et les euros.
Protocole et statistiques : backend/research/recherche.py. Aucune clé, aucun ordre, aucune activation.

  python scripts/recherche_patch15.py --out reports-ci
  python scripts/recherche_patch15.py --synthetique --out /tmp/r     # contrôle du programme (AUCUNE valeur probante)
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

from backend.core.config import ROOT, HardLimits, load_strategy_params  # noqa: E402
from backend.research import recherche as R  # noqa: E402
from backend.research.portefeuille import Parametres, simuler_portefeuille  # noqa: E402
from backend.strategies.base import Signals, build_strategies  # noqa: E402
from backend.strategies.cycle import Regles, estimer, seuil_tests_multiples, simuler  # noqa: E402
from backend.strategies.horizons import HORIZONS, long_accumulation, long_cassure  # noqa: E402

J = 86_400_000
PAS = {"15m": 900_000, "1h": 3_600_000, "1d": J}
REGISTRE = ROOT / "docs" / "research" / "registre_essais.json"
UNIVERS = ("BTC-EUR,ETH-EUR,SOL-EUR,XRP-EUR,ADA-EUR,DOGE-EUR,LTC-EUR,DOT-EUR,LINK-EUR,AVAX-EUR,TRX-EUR,BCH-EUR,"
           "XLM-EUR,ATOM-EUR,UNI-EUR,AAVE-EUR,NEAR-EUR,ETC-EUR,FIL-EUR,ALGO-EUR,HBAR-EUR,ICP-EUR,XTZ-EUR,SHIB-EUR,"
           "PEPE-EUR,SUI-EUR,APT-EUR,ARB-EUR,OP-EUR,INJ-EUR")


def charger(root: str, marches: list[str], iv: str) -> dict[str, pd.DataFrame]:
    from backend.data.store import CandleStore
    st, out = CandleStore(root), {}
    for m in marches:
        try:
            df = st.load_real(m, iv)
        except Exception:  # noqa: BLE001 — absent : signalé par la section « données »
            continue
        if len(df):
            out[m] = df
    return out


def synthetique(marches: list[str], iv: str) -> dict[str, pd.DataFrame]:
    from backend.research.synthetic import synthetic_universe
    n = {"15m": 8000, "1h": 6000, "1d": 1500}[iv]
    d = synthetic_universe(marches, n, seed=13)
    f = PAS[iv] / 3_600_000
    for df in d.values():
        df.index = (df.index[0] // PAS[iv] * PAS[iv] + (df.index - df.index[0]) * f).astype("int64")
    return d


def porte_patch15(df: pd.DataFrame, sig: Signals, r: Regles, seuil: float) -> Signals:
    """Politique du PATCH 15 actuel : une entrée n'est prise que si les cycles complets PASSÉS (terminés) de la règle
    sur ce marché ont n ≥ 20, une espérance > 0 et t ≥ seuil corrigé. Causal."""
    cyc = sorted(simuler(df, sig, r), key=lambda x: x["sortie"])
    ok = np.zeros(len(df), bool)
    nets: list[float] = []
    j = 0
    for t in range(len(df)):
        while j < len(cyc) and cyc[j]["sortie"] <= t:
            nets.append(cyc[j]["net"])
            j += 1
        if sig.entry[t] and len(nets) >= 20:
            e = estimer(nets)
            ok[t] = (e["moyenne"] or 0) > 0 and (e["t"] or 0) >= seuil
    return Signals(sig.entry & ok, sig.exit, sig.strength, sig.max_bars)


def regime_par_jour(d1: dict[str, pd.DataFrame]) -> dict[str, pd.Series]:
    return {m: pd.Series(R.regimes(df), index=df.index.astype("int64") // J) for m, df in d1.items()}


def evaluer(nom: str, data: dict[str, pd.DataFrame], sigs: dict[str, Signals], r: Regles, reg: dict[str, pd.Series],
            essais: int, limites: Any, debut: int | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {"nom": nom}
    for cap in (100.0, 500.0):
        p = Parametres.depuis_limites(cap, limites)
        res = simuler_portefeuille(data, sigs, r, p, debut=debut)
        if not res.get("disponible"):
            return {"nom": nom, "disponible": False}
        tr = res["trades"]
        net = np.array([t.proceeds_eur / t.cost_eur - 1 for t in tr]) if tr else np.array([])
        brut = np.array([t.exit_px / t.entry_px - 1 for t in tr]) if tr else np.array([])
        g, pe = net[net > 0], net[net <= 0]
        dj = R.jours(res["valeur"])
        bs = R.bootstrap_stationnaire(dj, tirages=1000) if len(dj) > 30 else None
        deg = simuler_portefeuille(data, sigs, r.degradees(), p, debut=debut)
        par_reg: dict[str, list[float]] = {}
        for t, x in zip(tr, net, strict=True):
            g_ = reg.get(t.market)
            lab = str(g_.get(t.entry_ts // J - 1, "indetermine")) if g_ is not None else "indetermine"
            par_reg.setdefault(lab, []).append(float(x))
        out[f"{int(cap)}_eur"] = {
            "valeur_finale": res["valeur_finale"], "resultat_eur": res["resultat_eur"], "rendement": res["rendement"],
            "baisse_max": res["baisse_max"], "baisse_max_liquidation": res["baisse_max_liquidation"],
            "frais_eur": res["frais_eur"], "transactions": len(tr),
            "positions_ouvertes_fin": res["positions_ouvertes_fin"], "refus": res["refus"],
            "ventes_partielles": len(res["ventes_partielles"]),
            "produit_partiel_positions_ouvertes_fin": res["produit_partiel_positions_ouvertes_fin"],
            "exposition": res["exposition_moyenne"], "bilan_economique": res["bilan_economique"],
            "rendement_brut_moyen": float(brut.mean()) if len(brut) else None,
            "rendement_net_moyen": float(net.mean()) if len(net) else None,
            "part_gagnantes_sans_frais_perdantes_avec": float(np.mean((brut > 0) & (net <= 0))) if len(net) else None,
            "taux_reussite": float(np.mean(net > 0)) if len(net) else None,
            "gain_moyen": float(g.mean()) if len(g) else None, "perte_moyenne": float(pe.mean()) if len(pe) else None,
            "profit_factor": float(g.sum() / -pe.sum()) if len(pe) and pe.sum() < 0 else None,
            "duree_moyenne_h": float(np.mean([(t.exit_ts - t.entry_ts) / 3.6e6 for t in tr])) if tr else None,
            "jours": int(len(dj)), "rendement_jour_moyen": float(dj.mean()) if len(dj) else None,
            "ic90_rendement_jour": [float(np.quantile(bs, 0.05)), float(np.quantile(bs, 0.95))] if bs is not None else None,
            "p_esperance_negative": float((bs <= 0).mean()) if bs is not None else None,
            "sharpe_deflate": R.sharpe_deflate(dj, essais),
            "par_regime": {k: {"n": len(v), "moyenne": float(np.mean(v))} for k, v in sorted(par_reg.items())},
            "degrade": {"resultat_eur": deg.get("resultat_eur"), "baisse_max": deg.get("baisse_max"),
                        "baisse_max_liquidation": deg.get("baisse_max_liquidation")},
        }
        if cap == 100.0:
            out["_jours"] = dj
            out["_valeur"] = res["valeur"]
    return out


def plis(dj: np.ndarray, k: int = 5) -> list[float]:
    if len(dj) < 5 * k:
        return []
    return [float(x.mean()) for x in np.array_split(dj, k)]


def verdict(x: dict[str, Any], rc: float | None) -> str:
    a = x.get("100_eur") or {}
    dsr = (a.get("sharpe_deflate") or {}).get("dsr")
    f = x.get("plis") or []
    if not a or a.get("transactions", 0) < 30:
        return "insuffisant : moins de 30 transactions"
    if (a.get("resultat_eur") or 0) <= 0:
        return "rejetée : résultat net négatif après frais (100 €)"
    if dsr is None or dsr < 0.95:
        return f"non démontrée : Sharpe dégonflé {dsr if dsr is None else round(dsr, 3)} < 0,95 (tests répétés)"
    if sum(1 for v in f if v > 0) < 4:
        return "non démontrée : instable dans le temps (< 4 plis chronologiques sur 5 positifs)"
    if (a.get("degrade") or {}).get("resultat_eur", -1) <= 0:
        return "fragile : négative en exécution dégradée"
    if rc is None or rc >= 0.10:
        return "prometteuse mais le Reality Check global ne rejette pas le hasard (p ≥ 0,10)"
    return "PROMETTEUSE : validation PROSPECTIVE requise avant toute autorisation"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=os.environ.get("NELYQOR_MARKET_DATA", str(ROOT / "data" / "market")))
    ap.add_argument("--univers", default=UNIVERS)
    ap.add_argument("--out", default="reports")
    ap.add_argument("--synthetique", action="store_true")
    a = ap.parse_args()
    t0 = time.time()
    univers = a.univers.split(",")
    src = {iv: (synthetique(univers[:6], iv) if a.synthetique else charger(a.root, univers, iv)) for iv in ("1d", "1h", "15m")}
    limites = HardLimits.load()
    btc = src["1d"].get("BTC-EUR")
    registre = json.loads(REGISTRE.read_text()) if REGISTRE.exists() else {"essais_cumules": 0, "etudes": []}
    rep: dict[str, Any] = {
        "version": "recherche-patch15-2", "genere_ms": int(time.time() * 1000),
        "source": "SYNTHÉTIQUE — contrôle du programme, AUCUNE valeur probante" if a.synthetique else
                  "RÉEL — API publique Bitvavo, bougies, aucune donnée reconstituée",
        "donnees": {iv: {m: R.verifier(df, PAS[iv]) for m, df in d.items()} for iv, d in src.items()},
        "periodes_consultees": registre.get("periodes_consultees", []),
    }
    reg = regime_par_jour(src["1d"])
    rep["profils"] = {m: {**R.profil(df, btc), "regimes": pd.Series(R.regimes(df)).value_counts().to_dict()}
                      for m, df in src["1d"].items()}
    # ---------------------------------------------------------------- liste des candidats (pré-enregistrée)
    cand: list[tuple[str, str, Regles, Any]] = []
    anciennes = {s.name: s.signals for s in build_strategies(load_strategy_params())}
    for k, f in anciennes.items():
        cand.append((f"ancien_moteur/{k}", "1h", Regles(), f))
    m_anc = len(anciennes) * max(1, len(src["1h"]))
    for k, f in anciennes.items():
        cand.append((f"patch15_actuel/{k}", "1h", Regles(),
                     lambda df, f=f: porte_patch15(df, f(df), Regles(), seuil_tests_multiples(m_anc))))
    for hz in HORIZONS.values():
        for k, f in hz.strategies.items():
            cand.append((f"horizon/{k}", hz.unite, hz.regles, f))
    hl = HORIZONS["long"].regles
    if btc is not None:
        cand += [("nouveau/tsmom28", "1d", hl, R.tsmom()),
                 ("nouveau/tsmom28_si_btc_haussier", "1d", hl, R.conditionnel_btc(R.tsmom(), btc)),
                 ("nouveau/accumulation_si_btc_haussier", "1d", hl, R.conditionnel_btc(long_accumulation, btc)),
                 ("nouveau/cassure55_si_btc_haussier", "1d", hl, R.conditionnel_btc(long_cassure, btc))]
    for nom_s, f in (("long_accumulation", long_accumulation), ("tsmom28", R.tsmom())):
        for var in ("suiveur", "partiel", "sans_invalidation"):
            cand.append((f"revente/{nom_s}_{var}", "1d", replace(hl, sortie=var), f))
        cand.append((f"revente/{nom_s}_sans_duree_min", "1d", replace(hl, min_hold=1), f))
        cand.append((f"ordre/{nom_s}_limite_faiseur", "1d", replace(hl, ordre="limite"), f))
    ml_meta: dict[str, Any] = {}
    for mdl in ("logistique", "arbre", "foret", "gradient_boosting"):
        cand.append((f"ia/{mdl}", "1d", hl, mdl))
    n_nouveaux = len(cand) + 2              # + 2 rotations
    essais = int(registre.get("essais_cumules", 15)) + n_nouveaux
    rep["essais"] = {"precedents": int(registre.get("essais_cumules", 15)), "cette_etude": n_nouveaux, "cumules": essais}
    # ---------------------------------------------------------------- évaluation
    res: dict[str, dict[str, Any]] = {}
    for nom, iv, r, f in cand:
        data = {m: df.dropna(subset=["open", "high", "low", "close"]) for m, df in src[iv].items() if len(df) >= 300}
        if not data:
            res[nom] = {"nom": nom, "disponible": False}
            continue
        sigs = {}
        for m, df in data.items():
            if isinstance(f, str):
                s, meta = R.signaux_ml(df, btc, f)
                ml_meta.setdefault(f, {})[m] = meta
                sigs[m] = s
            else:
                sigs[m] = f(df)
        x = evaluer(nom, data, sigs, r, reg, essais, limites)
        x["unite"] = iv
        x["plis"] = plis(x.get("_jours", np.array([])))
        res[nom] = x
    for filtre in (True, False):
        nom = f"nouveau/rotation_top3_{'si_btc_haussier' if filtre else 'toujours'}"
        if len(src["1d"]) >= 4:
            out: dict[str, Any] = {"nom": nom, "unite": "1d"}
            for cap in (100.0, 500.0):
                rr = R.rotation(src["1d"], btc, filtre_btc=filtre, capital=cap)
                dj = R.jours(rr["valeur"])
                bs = R.bootstrap_stationnaire(dj, tirages=1000) if len(dj) > 30 else None
                deg = R.rotation(src["1d"], btc, filtre_btc=filtre, capital=cap, frais=0.004, cout_ordre=0.0045)
                out[f"{int(cap)}_eur"] = {"valeur_finale": rr["valeur_finale"], "resultat_eur": rr["valeur_finale"] - cap,
                                          "rendement": rr["rendement"], "baisse_max": rr["baisse_max"],
                                          "frais_eur": rr["frais_eur"], "transactions": rr["echanges"],
                                          "jours": len(dj), "rendement_jour_moyen": float(dj.mean()) if len(dj) else None,
                                          "p_esperance_negative": float((bs <= 0).mean()) if bs is not None else None,
                                          "sharpe_deflate": R.sharpe_deflate(dj, essais),
                                          "degrade": {"resultat_eur": deg["valeur_finale"] - cap, "baisse_max": deg["baisse_max"]}}
                if cap == 100.0:
                    out["_jours"] = dj
            out["plis"] = plis(out["_jours"])
            res[nom] = out
    # ---------------------------------------------------------------- références
    refs: dict[str, Any] = {"euros": {"rendement": 0.0}}
    if btc is not None:
        b = btc["close"].to_numpy(float)
        refs["achat_conservation_btc"] = {"rendement": float(b[-1] / b[0] * (1 - 0.004) ** 2 - 1),
                                          "baisse_max": float(np.min(b / np.maximum.accumulate(b) - 1)),
                                          "debut_ms": int(btc.index[0])}
    ew = pd.DataFrame({m: d["close"] for m, d in src["1d"].items()}).dropna(how="all")
    if len(ew):
        rj = ew.pct_change().mean(axis=1).fillna(0)
        v = (1 + rj).cumprod()
        # PATCH 16 (N08) : clé historique conservée pour comparer aux rapports publiés, mais ce calcul est un
        # RÉÉQUILIBRAGE QUOTIDIEN À POIDS ÉGAUX SANS FRAIS, pas un achat-conservation. Témoins corrects ajoutés.
        refs["achat_conservation_univers_egal"] = {"rendement": float(v.iloc[-1] - 1),
                                                   "baisse_max": float((v / v.cummax() - 1).min()),
                                                   "nature": "rééquilibrage quotidien à poids égaux, sans frais "
                                                             "(nom historique trompeur)"}
        from backend.essai.temoins import achat_conservation_quantites_fixes, reequilibre_poids_egaux
        for nom_t, serie in (("achat_conservation_quantites_fixes",
                              achat_conservation_quantites_fixes(ew, frais=0.0025)),
                             ("reequilibrage_poids_egaux_avec_couts", reequilibre_poids_egaux(ew, cout=0.0035))):
            if len(serie):
                refs[nom_t] = {"rendement": float(serie.iloc[-1] - 1),
                               "baisse_max": float((serie / serie.cummax() - 1).min())}
    rep["references"] = refs
    # ---------------------------------------------------------------- tests globaux
    rc = R.reality_check({k: v["_jours"] for k, v in res.items() if len(v.get("_jours", [])) > 60})
    rep["reality_check"] = rc
    for k, v in res.items():
        v["verdict"] = verdict(v, rc.get("p_valeur")) if v.get("disponible", True) else "données indisponibles"
    # sélection chronologique (que le robot AURAIT choisi) : à chaque pli, stratégies dont l'historique AVANT le pli
    # avait un rendement journalier moyen > 0 avec P(≤ 0) < 10 % ; résultat mesuré sur le pli suivant seulement
    series = {k: pd.Series(v["_valeur"].to_numpy(), index=v["_valeur"].index) for k, v in res.items()
              if v.get("_valeur") is not None and len(v["_valeur"])}
    choix: list[dict[str, Any]] = []
    if series:
        t_all = sorted(set().union(*(set(s.index) for s in series.values())))
        bornes = np.linspace(len(t_all) * 0.4, len(t_all), 6).astype(int)
        for d0, d1 in zip(bornes[:-1], bornes[1:], strict=True):
            tdeb, tfin = t_all[d0], t_all[min(d1, len(t_all) - 1)]
            elus = []
            for k, s in series.items():
                passe = R.jours(s[s.index < tdeb])
                if len(passe) > 60 and passe.mean() > 0 and (R.bootstrap_stationnaire(passe, tirages=300) <= 0).mean() < 0.10:
                    elus.append(k)
            oos = [R.jours(series[k][(series[k].index >= tdeb) & (series[k].index < tfin)]) for k in elus]
            perf = float(np.mean([x.sum() for x in oos if len(x)])) if oos else 0.0
            choix.append({"debut_ms": int(tdeb), "fin_ms": int(tfin), "choisies": elus,
                          "rendement_pli_somme_jours": perf if elus else 0.0,
                          "note": "aucune stratégie retenue : euros" if not elus else ""})
    rep["selection_chronologique"] = choix
    # ---------------------------------------------------------------- accumulation : comprendre avant de modifier
    acc = res.get("horizon/long_accumulation")
    if acc and src["1d"]:
        cy = []
        for m, df in src["1d"].items():
            for c in simuler(df.dropna(subset=["close"]), long_accumulation(df.dropna(subset=["close"])), hl):
                cy.append({"marche": m, "annee": pd.Timestamp(int(df.index[c["entree"]]), unit="ms").year, **c})
        if cy:
            dfc = pd.DataFrame(cy)
            tot = dfc["net"].sum()
            top3 = dfc["net"].nlargest(3).sum()
            rep["accumulation"] = {
                "cycles": len(dfc), "esperance": float(dfc["net"].mean()),
                "par_annee": dfc.groupby("annee")["net"].agg(["count", "mean"]).round(4).to_dict("index"),
                "par_marche": dfc.groupby("marche")["net"].agg(["count", "mean"]).round(4).to_dict("index"),
                "sorties": dfc["raison"].value_counts().to_dict(),
                "part_des_3_meilleurs": float(top3 / tot) if tot > 0 else None,
                "sans_les_3_meilleurs": float(dfc["net"].drop(dfc["net"].nlargest(3).index).mean()),
            }
    rep["ia"] = {k: {"brier_moyen": float(np.nanmean([x["brier_moyen"] for x in v.values() if x["brier_moyen"] is not None]))
                     if any(x["brier_moyen"] is not None for x in v.values()) else None,
                     "brier_reference": float(np.nanmean([x["brier_reference"] for x in v.values()]))}
                 for k, v in ml_meta.items()}
    rep["resultats"] = {k: {kk: vv for kk, vv in v.items() if not kk.startswith("_")} for k, v in res.items()}
    prom = [k for k, v in res.items() if str(v.get("verdict", "")).startswith("PROMETTEUSE")]
    rep["conclusion"] = (f"{len(prom)} stratégie(s) prometteuse(s) : {', '.join(prom)} — en OBSERVATION jusqu'à une "
                         "validation prospective et l'autorisation du propriétaire." if prom else
                         "AUCUNE stratégie ne démontre une rentabilité robuste (tests répétés, stabilité chronologique, "
                         "exécution dégradée). Rien n'est autorisé à investir ; la recherche continue en observation.")
    rep["duree_s"] = round(time.time() - t0, 1)
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    tag = "synthetique" if a.synthetique else "bitvavo"
    (out / f"recherche_patch15_{tag}.json").write_text(json.dumps(rep, ensure_ascii=False, indent=1, default=str))
    md = resume(rep)
    (out / f"recherche_patch15_{tag}.md").write_text(md)
    print(md)
    return 0


def _p(x: Any, d: int = 2) -> str:
    return "—" if x is None else f"{x:+.{d}%}"


def resume(r: dict[str, Any]) -> str:
    li = [f"# Recherche PATCH 15 — {r['source']}", "",
          f"Essais cumulés (toutes études) : {r['essais']['cumules']} ; Reality Check global : p = "
          f"{r['reality_check'].get('p_valeur')} (meilleure : {r['reality_check'].get('meilleure')}).", "",
          "| stratégie | unité | 100 € → | 500 € → | baisse max cours / liquidation | transactions | brut moy. | net moy. | réussite | "
          "PF | P(≤0) | DSR | plis + | dégradé 100 € | verdict |", "|" + "---|" * 15]
    for k, v in r["resultats"].items():
        a, b = v.get("100_eur") or {}, v.get("500_eur") or {}
        dsr = (a.get("sharpe_deflate") or {}).get("dsr")
        pf = a.get("profit_factor")
        li.append(f"| {k} | {v.get('unite', '')} | {a.get('valeur_finale', 0):.2f} € | {b.get('valeur_finale', 0):.2f} € | "
                  f"{_p(a.get('baisse_max'), 1)} / {_p(a.get('baisse_max_liquidation'), 1)} | "
                  f"{a.get('transactions', '—')} | {_p(a.get('rendement_brut_moyen'))} | "
                  f"{_p(a.get('rendement_net_moyen'))} | {_p(a.get('taux_reussite'), 0)} | "
                  f"{'—' if pf is None else f'{pf:.2f}'} | {a.get('p_esperance_negative', '—')} | "
                  f"{'—' if dsr is None else f'{dsr:.3f}'} | {sum(1 for x in v.get('plis', []) if x > 0)}/{len(v.get('plis', []))} | "
                  f"{(a.get('degrade') or {}).get('resultat_eur', 0) or 0:+.2f} € | {v.get('verdict')} |")
    li += ["", "## Références", *(f"- {k} : {_p(v.get('rendement'))}" + (f", baisse max {_p(v.get('baisse_max'), 1)}"
                                                                         if v.get("baisse_max") is not None else "")
                                  for k, v in r["references"].items()),
           "", "## Sélection chronologique (ce que le robot aurait choisi)",
           *(f"- pli {i + 1} : {', '.join(c['choisies']) or 'aucune (euros)'} → {_p(c['rendement_pli_somme_jours'])}"
             for i, c in enumerate(r.get("selection_chronologique", []))),
           "", "## Accumulation long terme (analyse)", json.dumps(r.get("accumulation", {}), ensure_ascii=False),
           "", "## Apprentissage automatique (score de Brier hors échantillon vs référence)",
           *(f"- {k} : {v['brier_moyen']} vs {v['brier_reference']}" for k, v in r.get("ia", {}).items()),
           "", "## Conclusion", r["conclusion"], ""]
    return "\n".join(li)


if __name__ == "__main__":
    raise SystemExit(main())

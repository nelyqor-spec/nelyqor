#!/usr/bin/env python3
"""PATCH 19 — backtest CAUSAL : règles actuelles du robot contre une cassure de Bollinger EXPÉRIMENTALE.

Données : bougies 1 h RÉELLES de l'API publique Bitvavo (scripts/download_candles.py), aucune clé, aucun ordre.
Variantes comparées (toutes NETTES : frais taker 0,25 % par ordre, demi-écart 0,10 % et glissement 0,10 % par ordre) :
  A1  règles actuelles : 6 stratégies du moteur, stop 2,5 ATR fixe, invalidation, durée maximale (cycle.simuler) ;
  A2  A1 filtrée comme le moteur avant l'achat : cycles TERMINÉS des 3 000 dernières bougies du même marché et de la
      même stratégie, n ≥ 20, espérance > 0, t ≥ seuil corrigé des tests multiples (6 stratégies × 434 marchés) ;
  B   Bollinger (SMA 20, 2 écarts-types de population) + stop ATR + stop suiveur activé par la volatilité ;
  C   B + sécurisation du prix de revient (frais d'achat et de vente, écart, glissement) ;
  D   Bollinger avec sortie sur retour CONFIRMÉ sous la moyenne centrale (2 clôtures), même stop initial que B ;
  + variantes complémentaires : moyenne centrale montante, stop « structure », sortie cassure baissière, RSI, MACD.
Protocole :
- signal à la clôture, exécution à l'ouverture suivante ; stop relevé à une clôture appliqué à partir de la bougie
  SUIVANTE ; stop et objectif dans la même bougie : stop supposé (prudent) ; ouverture sous le stop : sortie à
  l'ouverture (saut de prix) ; trou dans la grille horaire : entrée indéterminée (aucune donnée imputée) ;
- réglage des paramètres de B, C, D sur la période de CALIBRATION (60 % les plus anciens de chaque marché), jugement sur
  la période de VALIDATION (40 % les plus récents) uniquement ; un seul horizon (1 h), fixé avant l'étude ;
- portefeuille simulé 1 000 € : montant arrondi au centime inférieur, minimum d'ordre 5 €, une position par marché,
  exposition ≤ 90 %, position ≤ 35 % ; deux dimensionnements : NOTIONNEL (10 % du capital, résultats « bruts ») et
  RISQUE COMPARABLE (0,5 % du capital perdu au stop, frais et glissement compris) ;
- perte maximale mesurée sur le capital RÉALISÉ (positions valorisées au coût tant qu'elles sont ouvertes : limite).
Aucune règle du moteur n'est modifiée par ce programme.

  python scripts/etude_bollinger.py --out ../etude_bollinger.json
  python scripts/etude_bollinger.py --synthetique     # contrôle du programme (AUCUNE valeur probante)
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
from backend.strategies.bollinger import BollingerCassure  # noqa: E402
from backend.strategies.cycle import Regles, seuil_tests_multiples, simuler  # noqa: E402

MARCHES = ("BTC-EUR,ETH-EUR,SOL-EUR,XRP-EUR,ADA-EUR,DOGE-EUR,LTC-EUR,DOT-EUR,LINK-EUR,AVAX-EUR,NEAR-EUR,BCH-EUR,"
           "TRX-EUR,XLM-EUR,ATOM-EUR,UNI-EUR,AAVE-EUR,SHIB-EUR,ETC-EUR,HBAR-EUR,ALGO-EUR,FIL-EUR,INJ-EUR,TAO-EUR")
PAS = 3_600_000
PART_CALIBRATION = 0.6
HISTOIRE_MOTEUR = 3000                     # backend/runner.py HISTORY_BARS
SEUIL_MOTEUR = seuil_tests_multiples(6 * 434)
BASE = Regles(demi_ecart=0.001, glissement=0.001, rejeter_stop_franchi=True)
REBOND_BARRES = 24


def charger(root: str, markets: list[str]) -> dict[str, pd.DataFrame]:
    from backend.data.store import CandleStore
    st = CandleStore(root)
    out = {}
    for m in markets:
        try:
            df = st.load_real(m, "1h")
        except Exception:  # noqa: BLE001,S112 — marché absent : visible dans la liste des marchés du rapport
            continue
        if len(df) >= 2000:
            out[m] = df
    return out


def synthetique(markets: list[str]) -> dict[str, pd.DataFrame]:
    from backend.research.synthetic import synthetic_universe
    data = synthetic_universe(markets[:6], 6000, seed=23)
    for df in data.values():
        df.index = (1_600_000_000_000 + np.arange(len(df)) * PAS).astype("int64")
    return data


def pas_grille(df: pd.DataFrame) -> int | None:
    if not pd.api.types.is_integer_dtype(df.index.dtype):
        return None
    d = np.diff(df.index.to_numpy(dtype=np.int64))
    return PAS if len(d) and (d > 0).all() and (d % PAS == 0).all() else None


def trades(mk: str, df: pd.DataFrame, nom: str, cyc: list[dict[str, Any]], a_v: np.ndarray, r: Regles,
           regime: pd.Series | None) -> list[dict[str, Any]]:
    """Enrichit les cycles : horodatages, coûts, gain latent maximal (bénéfices rendus), rebond après la sortie."""
    idx = df.index.to_numpy(dtype=np.int64)
    h, c = df["high"].to_numpy(float), df["close"].to_numpy(float)
    co = r.demi_ecart + r.glissement
    out = []
    for x in cyc:
        e, j, i = x["entree"], x["sortie"], x["signal"]
        px_e = x["px_entree"]
        mfe_brut = float(np.nanmax(h[e:j + 1])) if j >= e else px_e
        mfe_net = mfe_brut * (1 - co) * (1 - r.frais) / (px_e * (1 + x["frais_entree"])) - 1
        sortie_mid = x["px_sortie_reste"] / (1 - co)
        apres = c[j + 1: j + 1 + REBOND_BARRES]
        rebond = bool(len(apres) and np.nanmax(apres) >= sortie_mid + float(a_v[i]))
        perte_stop = 1 - x["stop_initial"] * (1 - co) * (1 - r.frais) / (px_e * (1 + x["frais_entree"]))
        out.append({"marche": mk, "variante": nom, "ts_signal": int(idx[i]), "ts_entree": int(idx[e]),
                    "ts_sortie": int(idx[j]), "net": x["net"], "raison": x["raison"], "barres": x["barres"],
                    "mfe_net": float(mfe_net), "rebond_apres_sortie": rebond, "perte_au_stop": float(perte_stop),
                    "cout_frac": float(x["frais_entree"] + r.frais * (1 + x["brut"]) + 2 * co),
                    "regime": None if regime is None else str(regime.asof(idx[i]) if len(regime) else None)})
    return out


def regimes_btc(btc: pd.DataFrame | None) -> pd.Series | None:
    """Régime de marché à l'entrée : variation de BTC-EUR sur 30 jours (> +10 % haussier, < −10 % baissier)."""
    if btc is None:
        return None
    ch = btc["close"].pct_change(24 * 30)
    return pd.Series(np.where(ch > 0.10, "haussier", np.where(ch < -0.10, "baissier", "neutre")), index=btc.index)


def filtre_moteur(liste: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """A2 : n'accepte un signal que si l'estimation CAUSALE du moteur l'aurait jugé démontré."""
    par_cle: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for x in liste:
        par_cle.setdefault((x["marche"], x["strategie"]), []).append(x)
    out = []
    for cyc in par_cle.values():
        cyc.sort(key=lambda x: x["ts_signal"])
        for k, x in enumerate(cyc):
            debut = x["ts_signal"] - HISTOIRE_MOTEUR * PAS
            passes = np.asarray([y["net"] for y in cyc[:k] if y["ts_sortie"] <= x["ts_signal"] and
                                 y["ts_signal"] >= debut])
            if len(passes) < 20:
                continue
            m, sd = float(passes.mean()), float(passes.std(ddof=1))
            if m > 0 and sd > 0 and m / (sd / np.sqrt(len(passes))) >= SEUIL_MOTEUR:
                out.append(x)
    return out


def portefeuille(liste: list[dict[str, Any]], mode: str, capital: float = 1000.0) -> dict[str, Any]:
    """Simulation chronologique d'un portefeuille unique (voir protocole)."""
    ev = sorted(liste, key=lambda x: (x["ts_entree"], x["marche"]))
    cash, ouvertes = capital, []
    courbe, frais, achete, n, refus = [capital], 0.0, 0.0, 0, {"minimum": 0, "exposition": 0, "marche_occupe": 0}
    pic, dd = capital, 0.0
    nets: list[float] = []

    def realiser(jusqua: int) -> None:
        nonlocal cash, pic, dd, frais
        for p in sorted([p for p in ouvertes if p["ts_sortie"] <= jusqua], key=lambda p: p["ts_sortie"]):
            ouvertes.remove(p)
            cash += p["montant"] * (1 + p["net"])
            frais += p["montant"] * p["cout_frac"]
            eq = cash + sum(q["montant"] for q in ouvertes)
            courbe.append(eq)
            pic = max(pic, eq)
            dd = max(dd, 1 - eq / pic)

    for x in ev:
        realiser(x["ts_entree"])
        eq = cash + sum(q["montant"] for q in ouvertes)
        if any(q["marche"] == x["marche"] for q in ouvertes):
            refus["marche_occupe"] += 1
            continue
        if mode == "risque":
            montant = 0.005 * eq / max(x["perte_au_stop"], 1e-4)
        else:
            montant = 0.10 * eq
        montant = min(montant, 0.35 * eq, 0.90 * eq - sum(q["montant"] for q in ouvertes), cash - 0.10 * eq)
        montant = float(np.floor(max(0.0, montant) * 100) / 100)
        if montant < 5.0:
            refus["minimum" if montant > 0 else "exposition"] += 1
            continue
        cash -= montant
        achete += montant
        n += 1
        nets.append(x["net"])
        ouvertes.append({**x, "montant": montant})
    realiser(2**62)
    fin = cash
    return {"mode": mode, "capital_final": round(fin, 2), "rendement_net": fin / capital - 1,
            "perte_maximale_realisee": dd, "trades": n, "refus": refus, "frais_et_couts_eur": round(frais, 2),
            "rotation": achete / float(np.mean(courbe)) if courbe else None,
            "esperance_par_trade": float(np.mean(nets)) if nets else None}


def statistiques(liste: list[dict[str, Any]]) -> dict[str, Any]:
    if not liste:
        return {"trades": 0}
    net = np.asarray([x["net"] for x in liste])
    mfe = np.asarray([x["mfe_net"] for x in liste])
    rendus = mfe - net
    sorties_protection = [x for x in liste if x["raison"] == "stop"]
    r_mult = net / np.maximum(1e-4, np.asarray([x["perte_au_stop"] for x in liste]))
    par_regime: dict[str, Any] = {}
    for g in ("haussier", "neutre", "baissier"):
        sel = net[[x["regime"] == g for x in liste]]
        if len(sel):
            par_regime[g] = {"trades": int(len(sel)), "esperance": float(sel.mean()), "gagnants": float((sel > 0).mean())}
    return {"trades": int(len(net)), "esperance_nette": float(net.mean()), "mediane_nette": float(np.median(net)),
            "t": float(net.mean() / (net.std(ddof=1) / np.sqrt(len(net)))) if len(net) > 2 and net.std() > 0 else None,
            "gagnants": float((net > 0).mean()), "esperance_en_R": float(r_mult.mean()),
            "benefices_rendus_moyens": float(rendus[mfe > 0].mean()) if (mfe > 0).any() else 0.0,
            "part_gain_2pct_termine_perdant": float(((mfe >= 0.02) & (net <= 0)).mean()),
            "sorties_au_stop": len(sorties_protection),
            "rebond_apres_sortie_au_stop": (sum(x["rebond_apres_sortie"] for x in sorties_protection) /
                                            len(sorties_protection)) if sorties_protection else None,
            "duree_mediane_h": float(np.median([x["barres"] for x in liste])),
            "par_raison": pd.Series([x["raison"] for x in liste]).value_counts().to_dict(), "par_regime": par_regime,
            "par_marche": {m: {"trades": int(len(g)), "esperance": float(g.mean()), "gagnants": float((g > 0).mean())}
                           for m, g in pd.Series(net, index=[x["marche"] for x in liste]).groupby(level=0)}}


def evaluer(liste: list[dict[str, Any]], bornes: dict[str, int]) -> dict[str, Any]:
    out = {}
    for per in ("calibration", "validation"):
        sel = [x for x in liste if (x["ts_signal"] < bornes[x["marche"]]) == (per == "calibration")]
        out[per] = {"statistiques": statistiques(sel), "notionnel": portefeuille(sel, "notionnel"),
                    "risque_comparable": portefeuille(sel, "risque")}
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--markets", default=MARCHES)
    ap.add_argument("--root", default=os.environ.get("NELYQOR_MARKET_DATA", str(ROOT / "data" / "market")))
    ap.add_argument("--out", default="etude_bollinger.json")
    ap.add_argument("--synthetique", action="store_true")
    a = ap.parse_args()
    t0 = time.time()
    data = synthetique(a.markets.split(",")) if a.synthetique else charger(a.root, a.markets.split(","))
    regime = regimes_btc(data.get("BTC-EUR"))
    bornes = {m: int(df.index[int(len(df) * PART_CALIBRATION)]) for m, df in data.items()}
    atrs = {m: atr(df["high"].to_numpy(float), df["low"].to_numpy(float), df["close"].to_numpy(float))
            for m, df in data.items()}
    lacunes = {m: int((np.diff(df.index.to_numpy(dtype=np.int64)) != PAS).sum()) for m, df in data.items()}

    def lancer(nom: str, strat: Any, r: Regles) -> list[dict[str, Any]]:
        res = []
        for m, df in data.items():
            cyc = simuler(df, strat.signals(df), r, atr_v=atrs[m], pas_ms=pas_grille(df))
            for x in trades(m, df, nom, cyc, atrs[m], r, regime):
                res.append({**x, "strategie": strat.name})
        return res

    variantes: dict[str, list[dict[str, Any]]] = {}
    params: dict[str, Any] = {}
    # A — règles actuelles reproduites (cycle.simuler : la fonction que le moteur utilise pour estimer)
    a1: list[dict[str, Any]] = []
    for s in build_strategies(load_strategy_params()):
        a1 += lancer("A1", s, replace(BASE, rejeter_stop_franchi=False))
    variantes["A1_regles_actuelles_tous_signaux"] = a1
    variantes["A2_regles_actuelles_filtre_moteur"] = filtre_moteur(a1)
    # B — grille réglée sur la CALIBRATION seulement (critère : rendement à risque comparable)
    grille = [(kb, sa, ks, act) for kb in (2.0, 2.5) for sa in (2.0, 3.0) for ks in (2.0, 3.0, 4.0) for act in (1.0, 2.0)]

    def score(liste: list[dict[str, Any]]) -> float:
        cal = [x for x in liste if x["ts_signal"] < bornes[x["marche"]]]
        return portefeuille(cal, "risque")["rendement_net"] if len(cal) >= 30 else -1.0

    essais = []
    for kb, sa, ks, act in grille:
        r = replace(BASE, stop_atr=sa, sortie="suiveur_active", suiveur_atr=ks, activation_atr=act)
        liste = lancer("B", BollingerCassure({"k": kb, "sortie": "aucune"}), r)
        essais.append((score(liste), (kb, sa, ks, act), liste))
    essais.sort(key=lambda x: x[0], reverse=True)
    sc, (kb, sa, ks, act), best = essais[0]
    params["B"] = {"bande_k": kb, "stop_atr": sa, "suiveur_atr": ks, "activation_atr": act,
                   "score_calibration": sc, "combinaisons_essayees": len(grille)}
    variantes["B_bollinger_protection_volatilite"] = best
    rb = replace(BASE, stop_atr=sa, sortie="suiveur_active", suiveur_atr=ks, activation_atr=act)
    # C — sécurisation des frais : seuil réglé sur la calibration
    essais_c = []
    for sec in (1.0, 1.5, 2.0):
        liste = lancer("C", BollingerCassure({"k": kb, "sortie": "aucune"}),
                       replace(rb, sortie="securise_suiveur", securisation_atr=sec))
        essais_c.append((score(liste), sec, liste))
    essais_c.sort(key=lambda x: x[0], reverse=True)
    params["C"] = {**params["B"], "securisation_atr": essais_c[0][1], "score_calibration": essais_c[0][0]}
    variantes["C_bollinger_securisation_frais"] = essais_c[0][2]
    # D — retour confirmé sous la moyenne centrale, même stop initial que B (sans suiveur : effet de la sortie isolé)
    variantes["D_bollinger_retour_sous_moyenne"] = lancer("D", BollingerCassure({"k": kb, "sortie": "sma_confirmee"}),
                                                           replace(BASE, stop_atr=sa))
    # complémentaires (paramètres de B, aucune nouvelle sélection)
    variantes["B_moyenne_montante"] = lancer("Bp", BollingerCassure({"k": kb, "sortie": "aucune", "pente_n": 5}), rb)
    variantes["B_stop_structure"] = lancer("Bs", BollingerCassure({"k": kb, "sortie": "aucune"}),
                                           replace(rb, stop_mode="structure"))
    variantes["D_cassure_baissiere"] = lancer("Dl", BollingerCassure({"k": kb, "sortie": "cassure_baissiere"}),
                                              replace(BASE, stop_atr=sa))
    variantes["B_sortie_rsi"] = lancer("Br", BollingerCassure({"k": kb, "sortie": "rsi"}), rb)
    variantes["B_sortie_macd"] = lancer("Bm", BollingerCassure({"k": kb, "sortie": "macd"}), rb)

    rapport: dict[str, Any] = {
        "version": "etude-bollinger-1", "genere_ms": int(time.time() * 1000),
        "source": ("SYNTHÉTIQUE — contrôle du programme, AUCUNE valeur probante" if a.synthetique
                   else "RÉEL — API publique Bitvavo, bougies 1 h"),
        "marches": {m: {"debut": pd.to_datetime(int(df.index[0]), unit="ms").isoformat(),
                        "fin": pd.to_datetime(int(df.index[-1]), unit="ms").isoformat(), "bougies": len(df),
                        "ruptures_de_grille": lacunes[m],
                        "debut_validation": pd.to_datetime(bornes[m], unit="ms").isoformat()} for m, df in data.items()},
        "regles_execution": BASE.__dict__, "seuil_t_moteur": SEUIL_MOTEUR, "parametres_regles_sur_calibration": params,
        "protocole": __doc__, "variantes": {k: evaluer(v, bornes) for k, v in variantes.items()},
        "limites": ["A2 reproduit le FILTRE statistique du moteur, pas son classement entre opportunités, son "
                    "dimensionnement (log-croissance, Kelly) ni ses filtres de liquidité et d'écart en direct",
                    "écart et glissement fixes (0,10 % chacun par ordre) au lieu de l'écart réel du carnet",
                    "bougies 1 h : l'ordre intra-bougie est inconnu (hypothèse prudente : stop d'abord)",
                    "perte maximale mesurée sur le capital réalisé (positions ouvertes au coût)"]}
    rapport["duree_s"] = round(time.time() - t0, 1)
    Path(a.out).write_text(json.dumps(rapport, ensure_ascii=False, indent=1, default=str))
    print(resume(rapport))
    return 0


def _p(x: Any) -> str:
    return "—" if x is None else f"{x:+.2%}"


def resume(r: dict[str, Any]) -> str:
    li = [f"# Étude Bollinger PATCH 19 — {r['source']}", f"{len(r['marches'])} marchés ; seuil t moteur "
          f"{r['seuil_t_moteur']:.2f} ; paramètres réglés sur calibration : {json.dumps(r['parametres_regles_sur_calibration'])}",
          "", "| Variante (VALIDATION) | Trades | Espérance nette | Gagnants | Notionnel : rendement / perte max | "
          "Risque comparable : rendement / perte max | Frais € | Rendus moyens | Rebond après stop |",
          "|---|---|---|---|---|---|---|---|---|"]
    for k, v in r["variantes"].items():
        s, n, rc = v["validation"]["statistiques"], v["validation"]["notionnel"], v["validation"]["risque_comparable"]
        li.append(f"| {k} | {s.get('trades')} | {_p(s.get('esperance_nette'))} | "
                  f"{'—' if s.get('gagnants') is None else f'{s['gagnants']:.0%}'} | {_p(n['rendement_net'])} / "
                  f"{_p(-n['perte_maximale_realisee'])} | {_p(rc['rendement_net'])} / {_p(-rc['perte_maximale_realisee'])} | "
                  f"{rc['frais_et_couts_eur']} | {_p(s.get('benefices_rendus_moyens'))} | "
                  f"{'—' if s.get('rebond_apres_sortie_au_stop') is None else f'{s['rebond_apres_sortie_au_stop']:.0%}'} |")
    li += ["", "| Variante | Calibration : trades / espérance | Validation : t / espérance en R / durée médiane h | "
           "Validation haussier | neutre | baissier | BCH-EUR (validation) | Sorties (validation) |",
           "|---|---|---|---|---|---|---|---|"]
    for k, v in r["variantes"].items():
        c, s = v["calibration"]["statistiques"], v["validation"]["statistiques"]
        if not s.get("trades"):
            li.append(f"| {k} | {c.get('trades')} / {_p(c.get('esperance_nette'))} | — | — | — | — | — | — |")
            continue
        g = s.get("par_regime", {})
        reg = [f"{g[x]['trades']} / {_p(g[x]['esperance'])}" if x in g else "—" for x in ("haussier", "neutre", "baissier")]
        b = s.get("par_marche", {}).get("BCH-EUR")
        bch = f"{b['trades']} / {_p(b['esperance'])} / {b['gagnants']:.0%}" if b else "—"
        t = "—" if s.get("t") is None else f"{s['t']:.2f}"
        li.append(f"| {k} | {c.get('trades')} / {_p(c.get('esperance_nette'))} | {t} / {s['esperance_en_R']:+.2f} R / "
                  f"{s['duree_mediane_h']:.0f} | {' | '.join(reg)} | {bch} | {json.dumps(s.get('par_raison'))} |")
    li += ["", "Données : " + "; ".join(f"{m} {d['debut'][:10]}→{d['fin'][:10]} ({d['bougies']} bougies, "
                                      f"{d['ruptures_de_grille']} ruptures, validation dès {d['debut_validation'][:10]})"
                                      for m, d in r["marches"].items()),
           "", "Limites : " + " ; ".join(r["limites"])]
    li.append(f"\nDurée {r['duree_s']} s")
    return "\n".join(li)


if __name__ == "__main__":
    raise SystemExit(main())

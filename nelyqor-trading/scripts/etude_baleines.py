#!/usr/bin/env python3
"""PATCH 21 — étude de laboratoire de la surveillance des baleines sur TRANSACTIONS PUBLIQUES RÉELLES de Bitvavo.

Mêmes règles que le module en service (`backend/baleines/surveillance.py`, importé tel quel) :
- transactions regroupées en ordres (même côté, horodatages à ≤ 2 ms) ;
- ordre « baleine » : montant ≥ max(10 000 €, 99,5e centile des 4000 ordres PRÉCÉDENTS du marché), recalculé toutes les
  60 s ; avant 300 ordres observés : plancher de 50 000 € ;
- état sur 1 h à chaque clôture d'heure : accumulation (solde ≥ +60 % du volume baleine, ≥ 3 ordres), distribution
  (≤ −60 %), neutre, insuffisant. Paramètres fixés AVANT l'étude (pré-enregistrés dans le module) ; aucun n'est réglé ici.

Questions (réponses négatives comprises) :
1. Valeur prédictive : rendement du marché sur 1 h, 4 h et 24 h après chaque état, comparé à TOUTES les heures (référence),
   brut et net du coût d'un aller-retour (achat puis revente) ; intervalle de confiance par tirage de JOURNÉES.
2. Filtre expérimental : sur les trades des 8 stratégies expérimentales (bougies 15 min, règles figées du Patch 20,
   période couverte par les transactions), résultat net des trades refusés par le filtre (signal en distribution) contre
   les trades conservés.
Aucune donnée n'est inventée : hors de la période couverte par les transactions, rien n'est évalué.

  python scripts/etude_baleines.py --out ../etude_baleines.json
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

from backend.baleines.surveillance import (  # noqa: E402
    ETAT_MIN_ORDRES,
    ETAT_PART,
    PLANCHER_EUR,
    QUANTILE,
    etat_pression,
    regrouper_ordres,
    seuils_causaux,
)
from backend.core.config import ROOT  # noqa: E402

H = 3_600_000
JOUR = 86_400_000
HORIZONS = {"1h": 1, "4h": 4, "24h": 24}
COUT_AR = 2 * (0.0025 + 0.001 + 0.001)   # frais preneur + demi-écart + glissement, achat et vente


def charger_transactions(root: Path, markets: list[str]) -> dict[str, pd.DataFrame]:
    out = {}
    for m in markets:
        p = root / "trades" / f"{m}.parquet"
        if p.exists():
            t = pd.read_parquet(p)
            if len(t) >= 1000:
                out[m] = t
    return out


def synthetiques(markets: list[str], jours: int = 10, seed: int = 4) -> dict[str, pd.DataFrame]:
    """Transactions SYNTHÉTIQUES (tests du protocole uniquement ; le rapport l'indique en tête)."""
    rng = np.random.default_rng(seed)
    out = {}
    t0 = 1_700_000_000_000
    for i, m in enumerate(markets):
        n = jours * 8000
        ts = np.sort(t0 + rng.integers(0, jours * JOUR, n))
        px = 100 * (1 + i) * np.exp(np.cumsum(rng.normal(0, 0.0004, n)))
        q = rng.lognormal(0, 1.4, n) * 20 / (1 + i)
        side = np.where(rng.random(n) < 0.5, "buy", "sell")
        out[m] = pd.DataFrame({"timestamp": ts, "price": px.astype(str), "amount": q.astype(str), "side": side})
    return out


def etats_horaires(tr: pd.DataFrame) -> pd.DataFrame:
    """À chaque clôture d'heure T entièrement couverte : état 1 h des baleines (ordres de ]T−1h, T]), prix du dernier
    échange ≤ T, et prix aux horizons (dernier échange ≤ T + h) ; NaN au-delà de la période couverte."""
    ts = tr["timestamp"].to_numpy(dtype=np.int64)
    px = tr["price"].to_numpy(float)
    q = tr["amount"].to_numpy(float)
    buy = tr["side"].to_numpy() == "buy"
    o = np.argsort(ts, kind="stable")
    ts, px, q, buy = ts[o], px[o], q[o], buy[o]
    od = regrouper_ordres(ts, px, q, buy)
    seuil = seuils_causaux(od["ts"], od["eur"])
    bal = od["eur"] >= seuil
    debut, fin = (int(ts[0]) // H + 1) * H + H, int(ts[-1]) // H * H     # première heure : fenêtre complète d'une heure
    heures = np.arange(debut, fin + 1, H, dtype=np.int64)
    wts, weur, wbuy = od["ts"][bal], od["eur"][bal], od["buy"][bal]
    rows = []
    for T in heures:
        sel = (wts > T - H) & (wts <= T)
        a = float(weur[sel & wbuy].sum())
        v = float(weur[sel & ~wbuy].sum())
        k = int(np.searchsorted(ts, T, side="right")) - 1
        r = {"T": int(T), "etat": etat_pression(a, v, int(sel.sum())), "ordres": int(sel.sum()), "solde_eur": a - v,
             "prix": float(px[k]) if k >= 0 else np.nan}
        for nom, hh in HORIZONS.items():
            Th = T + hh * H
            if Th > ts[-1]:
                r[nom] = np.nan
            else:
                j = int(np.searchsorted(ts, Th, side="right")) - 1
                r[nom] = float(px[j]) / r["prix"] - 1
        rows.append(r)
    out = pd.DataFrame(rows)
    out.attrs.update(ordres=int(len(od["eur"])), baleines=int(bal.sum()), transactions=int(len(ts)),
                     seuil_median=float(np.median(seuil)), debut=int(ts[0]), fin=int(ts[-1]))
    return out


def ic_jours(x: pd.Series, jours: pd.Series, n: int = 2000, seed: int = 11) -> tuple[float, float] | None:
    """IC 90 % de la moyenne par tirage de JOURNÉES entières (dépendance intra-journalière respectée)."""
    d = pd.DataFrame({"x": x.to_numpy(), "j": jours.to_numpy()}).dropna()
    g = d.groupby("j")["x"]
    s, c = g.sum().to_numpy(), g.count().to_numpy()
    if len(s) < 5:
        return None
    rng = np.random.default_rng(seed)
    tir = rng.integers(0, len(s), (n, len(s)))
    m = s[tir].sum(1) / np.maximum(c[tir].sum(1), 1)
    return float(np.quantile(m, 0.05)), float(np.quantile(m, 0.95))


def predictif(tab: pd.DataFrame) -> dict[str, Any]:
    tab = tab.copy()
    tab["jour"] = tab["T"] // JOUR
    out: dict[str, Any] = {}
    for nom in HORIZONS:
        ref = tab[nom].dropna()
        bloc: dict[str, Any] = {"reference_toutes_heures": {"n": int(len(ref)), "moyenne": float(ref.mean()) if len(ref) else None}}
        for et in ("accumulation", "distribution", "neutre", "insuffisant"):
            s = tab.loc[tab["etat"] == et]
            x = s[nom].dropna()
            ic = ic_jours(s[nom], s["jour"])
            bloc[et] = {"n": int(len(x)), "journees": int(s.loc[x.index, "jour"].nunique()) if len(x) else 0,
                        "moyenne_brute": float(x.mean()) if len(x) else None,
                        "moyenne_nette_achat": float(x.mean() - COUT_AR) if len(x) else None,
                        "ecart_a_la_reference": float(x.mean() - ref.mean()) if len(x) and len(ref) else None,
                        "part_hausse": float((x > 0).mean()) if len(x) else None,
                        "ic90_brut": ic, "suffisant_100": bool(len(x) >= 100)}
        out[nom] = bloc
    return out


def filtre_strategies(tr: dict[str, pd.DataFrame], tabs: dict[str, pd.DataFrame], root_candles: str) -> dict[str, Any]:
    """Trades des 8 stratégies expérimentales (règles figées du Patch 20, bougies 15 min réelles) dont le SIGNAL tombe
    dans la période couverte par les transactions : refusés par le filtre (état 1 h = distribution à la dernière clôture
    d'heure ≤ signal) contre conservés."""
    from backend.data.store import CandleStore
    from backend.strategies import pro
    from backend.strategies.cycle import Regles, simuler
    pas = 15 * 60_000
    regles = Regles(demi_ecart=0.001, glissement=0.001, rejeter_stop_franchi=True, stop_mode="signal")
    store = CandleStore(root_candles)
    lignes = []
    for m, tab in tabs.items():
        try:
            df = store.load_real(m, "15m")
        except Exception:  # noqa: BLE001,S112 — bougies absentes : marché non évalué (visible dans le rapport)
            continue
        if len(df) < 500:
            continue
        etat = tab.set_index("T")["etat"]
        deb, fin = int(tab["T"].min()), int(tab["T"].max())
        for nom, cls in pro.STRATEGIES_PRO.items():
            if nom == "paires":
                continue
            try:
                sig = cls().signals(df)
                cyc = simuler(df, sig, regles, pas_ms=pas)
            except Exception:  # noqa: BLE001,S112 — stratégie inapplicable sur ce marché : ignorée
                continue
            for x in cyc:
                t_sig = int(df.index[x["signal"]]) + pas            # clôture de la bougie du signal
                if not deb <= t_sig <= fin:
                    continue
                T = t_sig // H * H
                e = etat.get(T)
                if e is None:
                    continue
                lignes.append({"marche": m, "strategie": nom, "ts": t_sig, "net": x["net"], "etat": e})
    if not lignes:
        return {"trades": 0, "note": "aucun trade des stratégies expérimentales dans la période couverte par les transactions"}
    d = pd.DataFrame(lignes)
    d["jour"] = d["ts"] // JOUR
    res: dict[str, Any] = {"trades": int(len(d)), "journees": int(d["jour"].nunique())}
    for g, s in (("refuses_par_le_filtre", d[d["etat"] == "distribution"]), ("conserves", d[d["etat"] != "distribution"]),
                 ("accumulation", d[d["etat"] == "accumulation"]), ("tous", d)):
        res[g] = {"n": int(len(s)), "esperance_nette": float(s["net"].mean()) if len(s) else None,
                  "gagnants": float((s["net"] > 0).mean()) if len(s) else None, "ic90": ic_jours(s["net"], s["jour"])}
    res["par_strategie"] = {k: {"n": int(len(s)), "refuses": int((s["etat"] == "distribution").sum()),
                                "esperance_tous": float(s["net"].mean()),
                                "esperance_conserves": float(s.loc[s["etat"] != "distribution", "net"].mean())
                                if (s["etat"] != "distribution").any() else None}
                            for k, s in d.groupby("strategie")}
    return res


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--markets", default="BTC-EUR,ETH-EUR,SOL-EUR,XRP-EUR,BCH-EUR,DOGE-EUR,LINK-EUR,ADA-EUR")
    ap.add_argument("--micro", default=os.environ.get("NELYQOR_MICRO", str(ROOT / "data" / "micro")))
    ap.add_argument("--root", default=os.environ.get("NELYQOR_MARKET_DATA", str(ROOT / "data" / "market")))
    ap.add_argument("--synthetique", action="store_true", help="transactions SYNTHÉTIQUES (test du protocole seulement)")
    ap.add_argument("--out", default="etude_baleines.json")
    a = ap.parse_args()
    t0 = time.time()
    mk = a.markets.split(",")
    tr = synthetiques(mk) if a.synthetique else charger_transactions(Path(a.micro), mk)
    tabs, couverture = {}, {}
    for m, t in tr.items():
        tab = etats_horaires(t)
        tabs[m] = tab
        couverture[m] = {**tab.attrs, "heures": int(len(tab)), "etats": tab["etat"].value_counts().to_dict(),
                         "debut": pd.Timestamp(tab.attrs["debut"], unit="ms").isoformat()[:16],
                         "fin": pd.Timestamp(tab.attrs["fin"], unit="ms").isoformat()[:16]}
    tout = pd.concat([t.assign(marche=m) for m, t in tabs.items()], ignore_index=True) if tabs else pd.DataFrame()
    rapport: dict[str, Any] = {
        "source": "SYNTHÉTIQUE (test du protocole, aucune conclusion)" if a.synthetique else
        "RÉEL — transactions publiques Bitvavo (API publique, aucune clé)",
        "genere": time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime()),
        "regles": {"quantile": QUANTILE, "plancher_eur": PLANCHER_EUR, "etat_part": ETAT_PART,
                   "etat_min_ordres": ETAT_MIN_ORDRES, "cout_aller_retour": COUT_AR},
        "couverture": couverture,
        "predictif_tous_marches": predictif(tout) if len(tout) else None,
        "predictif_par_marche": {m: predictif(t) for m, t in tabs.items()},
        "filtre_sur_strategies_experimentales": filtre_strategies(tr, tabs, a.root) if not a.synthetique else
        {"trades": 0, "note": "non évalué sur données synthétiques"},
        "limites": ["Période courte : celle des transactions publiques téléchargées (quelques semaines), un seul régime "
                    "de marché ; aucune conclusion durable.",
                    "Heures chevauchantes aux horizons 4 h et 24 h : les observations ne sont pas indépendantes (IC par "
                    "journées entières).",
                    "Coût aller-retour forfaitaire (frais preneur, demi-écart et glissement fixes), pas le carnet réel.",
                    "Aucune identité ni portefeuille : un « ordre baleine » est un gros ordre exécuté, rien de plus."],
        "duree_s": None}
    rapport["duree_s"] = round(time.time() - t0, 1)
    Path(a.out).write_text(json.dumps(rapport, ensure_ascii=False, indent=1, default=float))
    print(resume(rapport))
    return 0


def _p(x: Any) -> str:
    return "—" if x is None else f"{x * 100:+.3f} %"


def resume(r: dict[str, Any]) -> str:
    li = [f"Source : {r['source']} ; coût aller-retour {r['regles']['cout_aller_retour'] * 100:.2f} %"]
    for m, c in r["couverture"].items():
        li.append(f"  {m}: {c['transactions']} transactions, {c['ordres']} ordres, {c['baleines']} baleines, seuil médian "
                  f"{c['seuil_median']:.0f} €, {c['debut']} → {c['fin']}, états {c['etats']}")
    p = r.get("predictif_tous_marches") or {}
    for h, b in p.items():
        li.append(f"== horizon {h} : référence n={b['reference_toutes_heures']['n']} moyenne "
                  f"{_p(b['reference_toutes_heures']['moyenne'])}")
        for et in ("accumulation", "distribution", "neutre", "insuffisant"):
            x = b[et]
            ic = x["ic90_brut"]
            li.append(f"   {et:>13}: n={x['n']:>5} ({x['journees']} j) brut {_p(x['moyenne_brute'])} net achat "
                      f"{_p(x['moyenne_nette_achat'])} écart réf {_p(x['ecart_a_la_reference'])} hausse "
                      f"{x['part_hausse'] if x['part_hausse'] is None else round(x['part_hausse'], 3)} IC90 "
                      f"{'—' if not ic else f'[{_p(ic[0])} ; {_p(ic[1])}]'}{'' if x['suffisant_100'] else ' (n < 100)'}")
    f = r["filtre_sur_strategies_experimentales"]
    li.append(f"== filtre sur les stratégies expérimentales : {json.dumps(f, ensure_ascii=False, default=float)[:2500]}")
    return "\n".join(li)


if __name__ == "__main__":
    raise SystemExit(main())

"""PATCH 29 — étude du blocage des achats sur les VRAIES bougies 1 h de Bitvavo (API publique, aucune clé).

PRÉ-ENREGISTREMENT (fixé avant de lire les résultats ; aucun paramètre n'est ajusté ensuite)
------------------------------------------------------------------------------------------
Signaux : les six stratégies ACTIVES du moteur (`build_strategies`, paramètres de `config/strategies.json`), avec les
règles de cycle du moteur (`cycle.Regles()` : frais preneur 0,25 % par ordre, demi-écart 0,05 %, glissement 0,10 % par
ordre, latence d'une bougie, stop 2,5 ATR, invalidation, durée maximale, renouvellement).

Pour CHAQUE signal pris par une stratégie :
* résultat RÉALISÉ après tous les coûts = le cycle complet simulé à partir de ce signal (`cycle.simuler`) ;
* statistiques de la garde CONNUES au moment du signal = cycles de la même stratégie, sur le même marché, TERMINÉS
  avant la bougie du signal et ouverts dans les 3000 bougies précédentes (comme `DecisionEngine.evaluate_entry`) :
  effectif n, espérance nette, statistique t.

Classement des refus (comme le moteur) : historique insuffisant (n < 20), espérance négative ou nulle, seuil
statistique non atteint (t < k), accepté (t ≥ k).

Seuils comparés : k du moteur (Bonferroni α = 10 % sur 6 stratégies × marchés suivis), 3,0, 2,5, 2,0, 1,645, 1,0 et
0 (espérance positive seulement).

Jeux de données :
* DEV : 30 marchés EUR les plus échangés, signaux des 240 derniers jours ;
* TEST_A : mêmes marchés, signaux de J−480 à J−240 (période inédite) ;
* TEST_B : 40 autres marchés (rangs 30 à 69), signaux des 240 derniers jours (marchés inédits).

Règle de décision : un seuil plus bas que celui du moteur n'est retenu que si, sur DEV, TEST_A ET TEST_B, les signaux
qu'il accepte sont au moins 30, ont un résultat réalisé moyen positif et une statistique t (erreurs regroupées par
jour) supérieure à 2,45 (Bonferroni sur les 7 seuils, unilatéral 2,5 %). Sinon, le seuil du moteur est conservé.

Partie B (`--portefeuille`) : rejeu du VRAI moteur de décision (`DecisionEngine.evaluate_entry`, risque automatique,
dimensionnement, minimums, budget de perte, comparateur) heure par heure, 500 € fictifs, ancien moteur contre nouveau
moteur (même garde + exploration contrôlée du PATCH 29), sur les mêmes bougies.

  python scripts/etude_patch29.py --out reports/patch29 [--portefeuille]
"""
from __future__ import annotations

import argparse
import asyncio
import json
import math
import sys
import time
from collections import Counter
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

from backend.core.config import load_strategy_params  # noqa: E402
from backend.strategies.base import build_strategies  # noqa: E402
from backend.strategies.cycle import Regles, seuil_tests_multiples, simuler  # noqa: E402

H = 3_600_000
J = 86_400_000
FENETRE = 3000
N_MIN = 20
SEUILS_FIXES = (3.0, 2.5, 2.0, 1.645, 1.0, 0.0)
T_DECISION = 2.45


def t_groupe(x: np.ndarray, g: np.ndarray) -> tuple[float, float]:
    """Moyenne et t avec erreurs regroupées par jour (positions d'un même jour corrélées)."""
    n = len(x)
    if n < 3:
        return (float(x.mean()) if n else 0.0), 0.0
    m = float(x.mean())
    s = pd.Series(x - m).groupby(g).sum().to_numpy()
    G = len(s)
    if G < 2:
        return m, 0.0
    var = float((s ** 2).sum()) / n ** 2 * G / (G - 1)
    return m, (m / math.sqrt(var) if var > 0 else 0.0)


def signaux_marche(df: pd.DataFrame, strategies: list[Any], regles: Regles) -> list[dict[str, Any]]:
    """Chaque signal pris (cycle simulé) avec les statistiques de garde connues à la bougie du signal."""
    ts = df.index.to_numpy(np.int64)
    out: list[dict[str, Any]] = []
    for s in strategies:
        cyc = simuler(df, s.signals(df), regles)
        for c in cyc:
            i = c["signal"]
            passes = [x["net"] for x in cyc if x["sortie"] <= i - 1 and x["entree"] >= i - FENETRE]
            n = len(passes)
            moy = float(np.mean(passes)) if n else 0.0
            sd = float(np.std(passes, ddof=1)) if n > 1 else float("nan")
            t = moy / (sd / math.sqrt(n)) if n > 1 and sd == sd and sd > 0 else None
            out.append({"strategie": s.name, "ts": int(ts[i]), "net": float(c["net"]), "raison": c["raison"],
                        "barres": int(c["barres"]), "n": n, "esperance": moy, "t": t})
    return out


def classe(x: dict[str, Any], k: float) -> str:
    if x["n"] < N_MIN:
        return "historique_insuffisant"
    if x["esperance"] <= 0:
        return "esperance_negative"
    if (x["t"] or 0.0) < k:
        return "seuil_statistique"
    return "accepte"


def resume(xs: list[dict[str, Any]]) -> dict[str, Any]:
    if not xs:
        return {"n": 0}
    x = np.array([v["net"] for v in xs])
    m, t = t_groupe(x, np.array([v["ts"] // J for v in xs]))
    return {"n": len(xs), "net_moyen": round(m, 5), "net_median": round(float(np.median(x)), 5), "t": round(t, 2),
            "gagnants": round(float((x > 0).mean()), 3), "resultat_pour_100_eur": round(100 * m, 3),
            "stops": int(sum(v["raison"].startswith("stop") for v in xs))}


def etudier(sig: list[dict[str, Any]], k_moteur: float) -> dict[str, Any]:
    par_motif = {c: resume([x for x in sig if classe(x, k_moteur) == c])
                 for c in ("historique_insuffisant", "esperance_negative", "seuil_statistique", "accepte")}
    seuils = {}
    for k in (round(k_moteur, 3),) + SEUILS_FIXES:
        acc = [x for x in sig if classe(x, k) == "accepte"]
        seuils[str(k)] = resume(acc)
    strat = {s: resume([x for x in sig if x["strategie"] == s]) for s in sorted({x["strategie"] for x in sig})}
    return {"signaux": resume(sig), "par_motif_du_moteur": par_motif, "seuils": seuils, "par_strategie": strat}


async def telecharger(root: Path, rangs: tuple[int, int], jours: int) -> tuple[list[str], dict[str, Any], int]:
    from backend.data.downloader import download_market
    from backend.data.store import CandleStore
    from backend.market_data.bitvavo_rest import BitvavoREST

    rest = BitvavoREST()
    store = CandleStore(root)
    try:
        raw = {m["market"]: m for m in await rest.markets()}
        t24 = await rest.ticker_24h()
        vol = sorted(((float(x.get("volumeQuote") or 0), x["market"]) for x in t24
                      if str(x.get("market", "")).endswith("-EUR")
                      and raw.get(x["market"], {}).get("status") == "trading"), reverse=True)
        marches = [m for _, m in vol[rangs[0]:rangs[1]]]
        for m in marches:
            await download_market(rest, store, m, "1h", jours, pause_s=0.05)
    finally:
        await rest.client.aclose()
    return marches, raw, len(raw)


def charger(root: Path, marches: list[str]) -> dict[str, pd.DataFrame]:
    from backend.data.store import CandleStore

    store = CandleStore(root)
    out = {}
    for m in marches:
        d = store.load_real(m, "1h")
        if len(d) > FENETRE // 2:
            out[m] = d
    return out


# ------------------------------------------------------------------------------------------------ partie B
def comparer(data: dict[str, pd.DataFrame], raw: dict[str, Any], k: float, jours: int,
             strategies: list[Any]) -> dict[str, Any]:
    """Ancien moteur (sans contrôle d'obsolescence, sans exploration) contre nouveau moteur (PATCH 29), même garde,
    mêmes bougies, même portefeuille fictif de 500 €."""
    from backend.portfolio import decision as DEC

    ancien_age = DEC.AGE_MAX_SIGNAL
    try:
        DEC.AGE_MAX_SIGNAL = 10 ** 9
        ancien = rejouer(data, raw, k, jours, strategies, exploration=False)
    finally:
        DEC.AGE_MAX_SIGNAL = ancien_age
    nouveau = rejouer(data, raw, k, jours, strategies, exploration=True)
    return {"ancien": ancien, "nouveau": nouveau}


def rejouer(data: dict[str, pd.DataFrame], raw: dict[str, Any], k: float, jours: int, strategies: list[Any],
            exploration: bool, capital: float = 500.0) -> dict[str, Any]:
    """Rejeu horaire du VRAI `DecisionEngine` (risque automatique, garde, dimensionnement, minimums, budget de perte,
    comparateur, exploration) : achat à l'ouverture suivante (demi-écart + glissement + frais), stop testé sur le plus
    bas de chaque bougie, sorties de la stratégie par `evaluate_exit`. Aucune base de production n'est touchée."""
    from backend.core.config import HardLimits
    from backend.core.num import D
    from backend.market_data.models import MarketInfo
    from backend.market_data.universe import MarketState
    from backend.portfolio import exploration as XP
    from backend.portfolio.decision import DecisionEngine, HeldPosition

    params = load_strategy_params()
    de = DecisionEngine(build_strategies(params), HardLimits.load(), D("0.0025"), D("0.0015"),
                        params.get("risk_weights"))
    infos = {m: MarketInfo.from_bitvavo(raw[m]) for m in data}
    r0 = Regles()
    fin = min(int(d.index[-1]) for d in data.values())
    heures = list(range(fin - jours * 24 * H, fin + 1, H))
    # résultat réalisé de chaque signal (cycle complet du moteur) : sert à compter les occasions rentables manquées
    realise: dict[tuple[str, str, int], float] = {}
    entrees: dict[str, set[int]] = {}
    for m, df in data.items():
        ts = df.index.to_numpy(np.int64)
        tout: set[int] = set()
        for s in strategies:
            sig = s.signals(df)
            tout |= {int(x) for x in ts[np.asarray(sig.entry, dtype=bool)]}
            for c in simuler(df, sig, r0):
                realise[(m, s.name, int(ts[c["signal"]]))] = float(c["net"])
        entrees[m] = tout
    cout = r0.demi_ecart + r0.glissement
    cash, pos, ventes, courbe = capital, {}, [], []
    stats: Counter[str] = Counter()
    vus: set[tuple[str, str, int]] = set()
    manquees = {"refus_evalues": 0, "rentables": 0}
    for t in heures:
        px = {m: float(df.loc[t, "close"]) for m, df in data.items() if t in df.index}
        for m in list(pos):
            df, p = data[m], pos[m]
            if t not in df.index:
                continue
            row = df.loc[t]
            nxt = df.index[df.index > t]
            sortie, raison = None, ""
            if float(row["low"]) <= p["stop"]:
                sortie, raison = min(float(row["open"]), p["stop"]) * (1 - cout), "stop"
            elif len(nxt):
                w = df.loc[:t].tail(FENETRE)
                c = D(str(row["close"]))
                st = MarketState(infos[m], last_price=c, best_bid=c, best_ask=c)
                h = HeldPosition(m, D(str(p["qty"])), D(str(p["cout"] / p["qty"])), p["entree"], p["strategie"],
                                 D(str(p["stop"])), int((t - p["entree"]) // H))
                pr = de.evaluate_exit(infos[m], st, w, h)
                if pr.action == "vendre":
                    sortie, raison = float(df.loc[nxt[0], "open"]) * (1 - cout), pr.reasons[0]
            if sortie is not None:
                brut = p["qty"] * sortie
                net = brut * (1 - r0.frais) - p["cout"]
                cash += brut * (1 - r0.frais)
                ventes.append({"marche": m, "strategie": p["strategie"], "net_eur": round(net, 4), "raison": raison,
                               "exploration": p["exploration"]})
                del pos[m]
        equity = cash + sum(p["qty"] * px.get(m, p["cout"] / p["qty"]) for m, p in pos.items())
        courbe.append(equity)
        expo = sum(p["qty"] * px.get(m, 0.0) for m, p in pos.items())
        exp_ouv = [p for p in pos.values() if p["exploration"]]
        ctx = (XP.ContexteExploration(engage=D(str(round(sum(p["cout"] for p in exp_ouv), 2))), positions=len(exp_ouv))
               if exploration else None)
        for m, df in data.items():
            if t not in df.index or m in pos or t not in entrees[m]:
                continue
            w = df.loc[:t].tail(FENETRE)
            if len(w) < 250:
                continue
            c = D(str(round(float(w["close"].iloc[-1]), 10)))
            st = MarketState(infos[m], last_price=c, best_bid=c * D("0.9995"), best_ask=c * D("1.0005"),
                             quote_volume_24h=D(1_000_000))
            props = de.evaluate_entry(infos[m], st, w, D(str(round(equity, 2))), D(str(round(cash, 2))),
                                      D(str(round(expo, 2))), None, D(1_000_000), seuil_t=k, risque_auto=True,
                                      exploration=ctx)
            for pr in props:
                if pr.strategy == "-":
                    continue
                stats["signaux"] += 1
                if pr.action != "acheter":
                    stats["refuses"] += 1
                    cle = (m, pr.strategy, t)
                    if cle in realise and cle not in vus:     # épisode de signal réellement simulable
                        vus.add(cle)
                        manquees["refus_evalues"] += 1
                        manquees["rentables"] += int(realise[cle] > 0)
                    continue
                stats["acceptes"] += 1
                nxt = df.index[df.index > t]
                if not len(nxt):
                    continue
                montant = float(pr.amount_quote)
                frais = montant * r0.frais
                if montant + frais > cash:
                    stats["tresorerie"] += 1
                    continue
                prix = float(df.loc[nxt[0], "open"]) * (1 + cout)
                xp = (pr.details.get("experimental") or {}).get("type") == "exploration"
                cash -= montant + frais
                pos[m] = {"qty": montant / prix, "cout": montant + frais, "entree": int(nxt[0]),
                          "strategie": pr.strategy, "stop": float(pr.details["stop"]), "exploration": xp}
                stats["achats_exploration" if xp else "achats_principaux"] += 1
                if ctx is not None and xp:
                    ctx.engage += D(str(round(montant + frais, 2)))
                    ctx.positions += 1
                break
    fin_eq = cash + sum(p["qty"] * px.get(m, p["cout"] / p["qty"]) for m, p in pos.items())
    pic, dd = capital, 0.0
    for v in courbe + [fin_eq]:
        pic = max(pic, v)
        dd = min(dd, v / pic - 1)
    gagn = [v for v in ventes if v["net_eur"] > 0]
    return {"jours": jours, "marches": len(data), "signaux": stats["signaux"], "acceptes": stats["acceptes"],
            "refuses": stats["refuses"], "achats": stats["achats_principaux"] + stats["achats_exploration"],
            "achats_exploration": stats["achats_exploration"], "ventes": len(ventes),
            "taux_reussite": round(len(gagn) / len(ventes), 3) if ventes else None,
            "resultat_net_eur": round(fin_eq - capital, 2), "perte_max": round(dd, 4),
            "positions_ouvertes_fin": len(pos), "occasions_rentables_manquees": manquees,
            "ventes_detail": ventes[-30:]}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="reports/patch29")
    ap.add_argument("--cache", default=None, help="dossier des bougies (réutilisé d'un lancement à l'autre)")
    ap.add_argument("--portefeuille", action="store_true", help="partie B : rejeu du vrai moteur, ancien et nouveau")
    ap.add_argument("--jours-portefeuille", type=int, default=60)
    a = ap.parse_args()
    t0 = time.time()
    cache = Path(a.cache or (Path(a.out) / "_bougies"))
    top, raw, n_marches = asyncio.run(telecharger(cache, (0, 30), 480 + 130))
    autres, _, _ = asyncio.run(telecharger(cache, (30, 70), 240 + 130))
    k_moteur = seuil_tests_multiples(6 * n_marches)
    strategies = build_strategies(load_strategy_params())
    regles = Regles()
    d_top, d_autres = charger(cache, top), charger(cache, autres)
    fin = max(int(d.index[-1]) for d in d_top.values())
    sig_top = [dict(x, marche=m) for m, d in d_top.items() for x in signaux_marche(d, strategies, regles)]
    sig_autres = [dict(x, marche=m) for m, d in d_autres.items() for x in signaux_marche(d, strategies, regles)]
    jeux = {
        "DEV": [x for x in sig_top if x["ts"] >= fin - 240 * J],
        "TEST_A": [x for x in sig_top if fin - 480 * J <= x["ts"] < fin - 240 * J],
        "TEST_B": [x for x in sig_autres if x["ts"] >= fin - 240 * J],
    }
    res = {nom: etudier(s, k_moteur) for nom, s in jeux.items()}
    retenu = None
    for k in SEUILS_FIXES:
        if k >= k_moteur:
            continue
        ok = all((r["seuils"][str(k)].get("n", 0) >= 30 and (r["seuils"][str(k)].get("net_moyen") or 0) > 0
                  and (r["seuils"][str(k)].get("t") or 0) > T_DECISION) for r in res.values())
        if ok:
            retenu = k
            break
    out: dict[str, Any] = {
        "genere": time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime()),
        "marches": {"DEV_TEST_A": sorted(d_top), "TEST_B": sorted(d_autres)},
        "marches_suivis_par_le_moteur": n_marches, "k_moteur": round(k_moteur, 3),
        "regles": {"frais": regles.frais, "demi_ecart": regles.demi_ecart, "glissement": regles.glissement,
                   "stop_atr": regles.stop_atr, "n_min": N_MIN, "fenetre": FENETRE, "t_decision": T_DECISION},
        "jeux": res,
        "decision": {"seuil_retenu": retenu if retenu is not None else round(k_moteur, 3),
                     "change": retenu is not None,
                     "motif": ("un seuil plus bas satisfait la règle pré-enregistrée sur les trois jeux" if retenu is not None
                               else "aucun seuil plus bas ne donne un résultat réalisé positif et significatif sur les "
                                    "trois jeux : le seuil du moteur est conservé")},
    }
    # Sensibilité aux coûts : les refus « seuil statistique » deviennent-ils rentables avec des coûts plus faibles ?
    variantes = {"moteur": regles, "sans_glissement": Regles(glissement=0.0),
                 "frais_faiseur_sans_glissement": Regles(frais=0.0015, glissement=0.0),
                 "avant_tout_cout": Regles(frais=0.0, demi_ecart=0.0, glissement=0.0)}
    sens: dict[str, Any] = {}
    for nom, rv in variantes.items():
        st = [dict(x, marche=m) for m, d in d_top.items() for x in signaux_marche(d, strategies, rv)]
        sa = [dict(x, marche=m) for m, d in d_autres.items() for x in signaux_marche(d, strategies, rv)]
        js = {"DEV": [x for x in st if x["ts"] >= fin - 240 * J],
              "TEST_A": [x for x in st if fin - 480 * J <= x["ts"] < fin - 240 * J],
              "TEST_B": [x for x in sa if x["ts"] >= fin - 240 * J]}
        sens[nom] = {j: {"tous": resume(v), "seuil_statistique": resume([x for x in v if classe(x, k_moteur) ==
                                                                          "seuil_statistique"])}
                     for j, v in js.items()}
    out["sensibilite_couts"] = sens
    if a.portefeuille:
        out["portefeuille"] = {
            "DEV": comparer(d_top, raw, k_moteur, a.jours_portefeuille, strategies),
            "TEST_B": comparer(d_autres, raw, k_moteur, a.jours_portefeuille, strategies)}
    out["duree_s"] = round(time.time() - t0, 1)
    Path(a.out).mkdir(parents=True, exist_ok=True)
    (Path(a.out) / "etude_patch29.json").write_text(json.dumps(out, ensure_ascii=False, indent=1))
    print(json.dumps({k: v for k, v in out.items() if k != "marches"}, ensure_ascii=False, indent=1)[:12000])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

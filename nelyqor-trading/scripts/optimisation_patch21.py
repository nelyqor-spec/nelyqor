#!/usr/bin/env python3
"""PATCH 21 — poursuite de l'OPTIMISATION des 8 stratégies expérimentales (laboratoire seulement, rien n'est activé).

Le module `backend/strategies/pro.py` (règles pré-enregistrées au Patch 20) n'est PAS modifié : l'optimisation porte sur
les paramètres passés aux stratégies et sur les règles d'exécution du simulateur commun (`cycle.simuler`).

Axes explorés pour chaque stratégie (≈ 96 configurations) :
- unité de temps : 15 min, 1 h, 4 h (4 h = agrégation de 4 bougies 1 h COMPLÈTES, jamais de bougie partielle) ;
- paramètre propre à la stratégie (grille du Patch 20) ;
- horizon : durée maximale × 1 ou × 3 (positions plus longues : moins de frais par unité de mouvement) ;
- sortie : règle standard ou stop suiveur activé après un gain ;
- entrée : ordre au marché (preneur) ou ordre limité (faiseur, rempli seulement si le prix le traverse) ;
- régime : aucun filtre, ou sélection par régime pré-enregistrée (`pro.filtrer_regime`).

Protocole anti-surapprentissage (WALK-FORWARD, fenêtres d'évaluation jamais vues par le choix) :
- la période est découpée chronologiquement : 40 % d'apprentissage initial, puis 4 fenêtres de test de 15 % ;
- avant chaque fenêtre, la configuration est choisie sur les trades TERMINÉS avant son début (fenêtre croissante), par la
  borne basse prudente moyenne − 1 erreur type, avec au moins 100 trades et 30 journées distinctes ; si aucune
  configuration n'a une borne basse POSITIVE, la procédure reste EN EUROS pour cette fenêtre (aucun trade) ;
- le résultat publié est celui des trades des fenêtres de test, enchaînés : c'est la performance de la PROCÉDURE
  d'optimisation, pas de la meilleure configuration a posteriori (publiée à part, marquée non sélectionnable).

  python scripts/optimisation_patch21.py --out ../optimisation_patch21.json
"""
from __future__ import annotations

import argparse
import itertools
import json
import os
import sys
import time
from dataclasses import replace
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

from backend.core.config import ROOT  # noqa: E402
from backend.models.regime_pro import regime_marche  # noqa: E402
from backend.strategies import pro  # noqa: E402
from backend.strategies.cycle import Regles, simuler  # noqa: E402

Q, H, JOUR = 900_000, 3_600_000, 86_400_000
MARCHES = ("BTC-EUR,ETH-EUR,SOL-EUR,XRP-EUR,ADA-EUR,DOGE-EUR,LTC-EUR,DOT-EUR,LINK-EUR,AVAX-EUR,NEAR-EUR,BCH-EUR,TRX-EUR,"
           "XLM-EUR,ATOM-EUR,UNI-EUR,AAVE-EUR,SHIB-EUR,ETC-EUR,HBAR-EUR,ALGO-EUR,FIL-EUR,INJ-EUR,TAO-EUR")
BASE = Regles(demi_ecart=0.001, glissement=0.001, rejeter_stop_franchi=True, stop_mode="signal")
PARAM: dict[str, list[dict[str, Any]]] = {
    "break_retest": [{"tf_niveau": 4 * H}, {"tf_niveau": 24 * H}],
    "liquidity_sweep": [{"n_creux": 48}, {"n_creux": 96}],
    "vwap_pullback": [{"vol_min": 1.0}, {"vol_min": 1.5}],
    "opening_range": [{"compression": True}, {"compression": False}],
    "volume_profile": [{"n_profil": 96}, {"n_profil": 192}],
    "mean_reversion_pro": [{"rsi_max": 25.0}, {"rsi_max": 30.0}],
    "momentum_squeeze": [{"vol_min": 1.5}, {"vol_min": 2.0}],
}
UNITES = {"15m": Q, "1h": H, "4h": 4 * H}
HORIZONS = (1, 3)
SORTIES = ("standard", "suiveur_active")
ORDRES = ("marche", "limite")
REGIMES = ("aucun", "selection")
MIN_TRADES, MIN_JOURS, K_SE = 100, 30, 1.0
PART_INIT, N_FENETRES = 0.40, 4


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
            out[m] = df
    return out


def quatre_heures(df: pd.DataFrame) -> pd.DataFrame:
    """Bougies 4 h alignées UTC à partir de 4 bougies 1 h CONSÉCUTIVES et présentes (sinon la bougie 4 h est omise)."""
    g = df.groupby(df.index // (4 * H) * (4 * H))
    agg = g.agg(open=("open", "first"), high=("high", "max"), low=("low", "min"), close=("close", "last"),
                volume=("volume", "sum"), n=("close", "size"))
    agg = agg[agg["n"] == 4].drop(columns="n")
    agg.index = agg.index.astype("int64")
    return agg


def synthetique(markets: list[str], pas: int, n: int) -> dict[str, pd.DataFrame]:
    from backend.research.synthetic import synthetic_universe
    data = synthetic_universe(markets, n, seed=31)
    for df in data.values():
        df.index = (1_700_000_000_000 // pas * pas + np.arange(len(df)) * pas).astype("int64")
    return data


def configurations(nom: str) -> list[dict[str, Any]]:
    out = []
    for u, p, hz, so, od, rg in itertools.product(UNITES, PARAM[nom], HORIZONS, SORTIES, ORDRES, REGIMES):
        out.append({"unite": u, "params": p, "horizon": hz, "sortie": so, "ordre": od, "regime": rg})
    return out


def cle(c: dict[str, Any]) -> str:
    return (f"{c['unite']}|{json.dumps(c['params'], sort_keys=True)}|x{c['horizon']}|{c['sortie']}|{c['ordre']}|"
            f"{c['regime']}")


def trades_strategie(nom: str, data: dict[str, dict[str, pd.DataFrame]], regimes: dict[str, dict[str, np.ndarray]]
                     ) -> dict[str, list[tuple[int, int, float, str]]]:
    """Trades (ts_signal, ts_sortie, net, marché) de chaque configuration, sur toute la période."""
    res: dict[str, list[tuple[int, int, float, str]]] = {}
    cls = pro.STRATEGIES_PRO[nom]
    for u, pas in UNITES.items():
        for m, df in data[u].items():
            idx = df.index.to_numpy(dtype=np.int64)
            for p in PARAM[nom]:
                for hz in HORIZONS:
                    params = dict(p)
                    params["max_heures"] = cls.DEFAUTS.get("max_heures", 24) * hz
                    try:
                        sig0 = cls(params).signals(df)
                    except Exception:  # noqa: BLE001,S112 — configuration inapplicable (historique court) : ignorée
                        continue
                    for rg in REGIMES:
                        sig = pro.filtrer_regime(sig0, regimes[u][m], nom) if rg == "selection" else sig0
                        for so, od in itertools.product(SORTIES, ORDRES):
                            r = replace(BASE, sortie=so, ordre=od)
                            k = cle({"unite": u, "params": p, "horizon": hz, "sortie": so, "ordre": od, "regime": rg})
                            for x in simuler(df, sig, r, pas_ms=pas):
                                res.setdefault(k, []).append((int(idx[x["signal"]]), int(idx[x["sortie"]]),
                                                              float(x["net"]), m))
    return res


def borne(nets: np.ndarray) -> float:
    if len(nets) < 3:
        return -np.inf
    return float(nets.mean() - K_SE * nets.std(ddof=1) / np.sqrt(len(nets)))


def ic_jours(tr: list[tuple[int, int, float, str]], n: int = 2000, seed: int = 5) -> tuple[float, float] | None:
    if len(tr) < 10:
        return None
    s = pd.Series([x[2] for x in tr], index=[x[0] // JOUR for x in tr])
    g = s.groupby(level=0).agg(["sum", "count"])
    rng = np.random.default_rng(seed)
    t = rng.integers(0, len(g), (n, len(g)))
    m = g["sum"].to_numpy()[t].sum(1) / g["count"].to_numpy()[t].sum(1)
    return float(np.quantile(m, 0.05)), float(np.quantile(m, 0.95))


def stats(tr: list[tuple[int, int, float, str]]) -> dict[str, Any]:
    if not tr:
        return {"trades": 0, "esperance_nette": None, "resultat_cumule_simple": 0.0}
    x = np.asarray([t[2] for t in tr])
    return {"trades": int(len(x)), "journees": int(len({t[0] // JOUR for t in tr})), "esperance_nette": float(x.mean()),
            "gagnants": float((x > 0).mean()), "t": float(x.mean() / (x.std(ddof=1) / np.sqrt(len(x)))) if len(x) > 2
            and x.std() > 0 else None, "ic90_journees": ic_jours(tr), "resultat_cumule_simple": float(x.sum()),
            "suffisant_100": bool(len(x) >= 100)}


def walk_forward(par_cfg: dict[str, list[tuple[int, int, float, str]]], bornes: list[tuple[int, int]]
                 ) -> dict[str, Any]:
    oos: list[tuple[int, int, float, str]] = []
    choix = []
    for debut, fin in bornes:
        meilleur, b_max = None, 0.0     # borne basse > 0 exigée : sinon rester en euros
        for k, tr in par_cfg.items():
            app = [t for t in tr if t[1] < debut]                        # trades TERMINÉS avant la fenêtre
            if len(app) < MIN_TRADES or len({t[0] // JOUR for t in app}) < MIN_JOURS:
                continue
            b = borne(np.asarray([t[2] for t in app]))
            if b > b_max:
                meilleur, b_max = k, b
        test = [t for t in par_cfg.get(meilleur, []) if debut <= t[0] < fin] if meilleur else []
        oos += test
        choix.append({"fenetre": [pd.Timestamp(debut, unit="ms").isoformat()[:10], pd.Timestamp(fin, unit="ms").isoformat()[:10]], "configuration": meilleur or "EUROS (aucune borne basse positive)",
                      "borne_basse_apprentissage": b_max if meilleur else None, "test": stats(test)})
    return {"hors_echantillon": stats(oos), "choix": choix}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--markets", default=MARCHES)
    ap.add_argument("--root", default=os.environ.get("NELYQOR_MARKET_DATA", str(ROOT / "data" / "market")))
    ap.add_argument("--strategies", default=",".join(PARAM))
    ap.add_argument("--synthetique", action="store_true")
    ap.add_argument("--out", default="optimisation_patch21.json")
    a = ap.parse_args()
    t0 = time.time()
    mk = a.markets.split(",")
    if a.synthetique:
        d15, d1h = synthetique(mk, Q, 12000), synthetique(mk, H, 3000)
    else:
        d15, d1h = charger(a.root, mk, "15m", 8000), charger(a.root, mk, "1h", 2000)
    data = {"15m": d15, "1h": d1h, "4h": {m: quatre_heures(df) for m, df in d1h.items()}}
    data["4h"] = {m: df for m, df in data["4h"].items() if len(df) >= 500}
    regimes = {u: {m: regime_marche(df, UNITES[u]) for m, df in data[u].items()} for u in UNITES}
    ref = d1h.get("BTC-EUR") if "BTC-EUR" in d1h else next(iter(d1h.values()))
    t_deb, t_fin = int(ref.index[0]), int(ref.index[-1])
    duree = t_fin - t_deb
    starts = [t_deb + int(duree * (PART_INIT + i * (1 - PART_INIT) / N_FENETRES)) for i in range(N_FENETRES + 1)]
    bornes = list(zip(starts[:-1], starts[1:], strict=True))
    rapport: dict[str, Any] = {
        "source": "SYNTHÉTIQUE (test du protocole, aucune conclusion)" if a.synthetique else
        "RÉEL — API publique Bitvavo (bougies 15 min et 1 h ; 4 h agrégées)",
        "protocole": {"apprentissage_initial": PART_INIT, "fenetres_test": N_FENETRES, "critere": f"moyenne − {K_SE} × erreur type",
                      "min_trades": MIN_TRADES, "min_journees": MIN_JOURS, "configurations_par_strategie": None,
                      "couts": {"frais_preneur": BASE.frais, "frais_faiseur": BASE.frais_maker, "demi_ecart": BASE.demi_ecart,
                                "glissement": BASE.glissement},
                      "fenetres": [[pd.Timestamp(d, unit="ms").isoformat()[:10], pd.Timestamp(f, unit="ms").isoformat()[:10]]
                                   for d, f in bornes]},
        "donnees": {u: {m: [pd.Timestamp(int(df.index[0]), unit="ms").isoformat()[:10],
                            pd.Timestamp(int(df.index[-1]), unit="ms").isoformat()[:10], int(len(df))]
                        for m, df in data[u].items()} for u in UNITES},
        "strategies": {}, "global": None}
    tous: dict[str, list[tuple[int, int, float, str]]] = {}
    for nom in a.strategies.split(","):
        t1 = time.time()
        par_cfg = trades_strategie(nom, data, regimes)
        rapport["protocole"]["configurations_par_strategie"] = len(configurations(nom))
        wf = walk_forward(par_cfg, bornes)
        test_total = {k: [t for t in v if bornes[0][0] <= t[0] < bornes[-1][1]] for k, v in par_cfg.items()}
        classement = sorted(((stats(v)["esperance_nette"] or -1.0, k) for k, v in test_total.items() if len(v) >= MIN_TRADES),
                            reverse=True)
        meilleure = classement[0][1] if classement else None
        positives_ic = [k for k, v in test_total.items() if len(v) >= MIN_TRADES and (ic_jours(v) or (-1.0, -1.0))[0] > 0]
        rapport["strategies"][nom] = {
            "configurations_avec_trades": len(par_cfg),
            "walk_forward": wf,
            "meilleure_a_posteriori_NON_SELECTIONNABLE": {"configuration": meilleure,
                                                         "test": stats(test_total[meilleure]) if meilleure else None},
            "configurations_positives_sur_toute_la_periode_test": sum(1 for e, _ in classement if e > 0),
            "configurations_ic90_positif_sur_la_periode_test": len(positives_ic),
            "configurations_evaluees_100_trades": len(classement),
            "duree_s": round(time.time() - t1, 1)}
        for k, v in par_cfg.items():
            tous[f"{nom}|{k}"] = v
        print(f"{nom}: {len(par_cfg)} configurations, hors échantillon {json.dumps(wf['hors_echantillon'], default=float)}"
              f" ({time.time() - t1:.0f} s)", flush=True)
    rapport["global"] = walk_forward(tous, bornes)
    rapport["global"]["note"] = ("choix, avant chaque fenêtre, de la meilleure configuration TOUTES stratégies confondues "
                                 f"({len(tous)} candidates) : la sélection la plus large, donc la plus exposée au hasard")
    rapport["references"] = {"liquidites": {"rendement_net": 0.0}}
    rapport["duree_s"] = round(time.time() - t0, 1)
    Path(a.out).write_text(json.dumps(rapport, ensure_ascii=False, indent=1, default=float))
    print(resume(rapport))
    return 0


def _p(x: Any) -> str:
    return "—" if x is None else f"{x * 100:+.3f} %"


def resume(r: dict[str, Any]) -> str:
    li = [f"Source : {r['source']} ; fenêtres {r['protocole']['fenetres']} ; {r['protocole']['configurations_par_strategie']} "
          "configurations par stratégie"]
    for nom, s in r["strategies"].items():
        h = s["walk_forward"]["hors_echantillon"]
        mp = s["meilleure_a_posteriori_NON_SELECTIONNABLE"]
        li.append(f"== {nom} : HORS ÉCHANTILLON {h['trades']} trades, espérance {_p(h.get('esperance_nette'))}, IC90 "
                  f"{h.get('ic90_journees')}, t {h.get('t')} | meilleure a posteriori {mp['configuration']} -> "
                  f"{_p((mp['test'] or {}).get('esperance_nette'))} ({(mp['test'] or {}).get('trades')} trades) | "
                  f"configs > 0 : {s['configurations_positives_sur_toute_la_periode_test']}/"
                  f"{s['configurations_evaluees_100_trades']}, IC90 > 0 : {s['configurations_ic90_positif_sur_la_periode_test']}")
        for c in s["walk_forward"]["choix"]:
            li.append(f"     {c['fenetre']} {c['configuration']} borne {c['borne_basse_apprentissage']} -> "
                      f"{c['test']['trades']} trades {_p(c['test'].get('esperance_nette'))}")
    g = r["global"]["hors_echantillon"]
    li.append(f"== GLOBAL (toutes stratégies) : {g['trades']} trades, espérance {_p(g.get('esperance_nette'))}, IC90 "
              f"{g.get('ic90_journees')}")
    for c in r["global"]["choix"]:
        li.append(f"     {c['fenetre']} {c['configuration']} -> {c['test']['trades']} trades {_p(c['test'].get('esperance_nette'))}")
    return "\n".join(li)


if __name__ == "__main__":
    raise SystemExit(main())

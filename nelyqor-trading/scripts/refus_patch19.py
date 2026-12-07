#!/usr/bin/env python3
"""PATCH 21 — Les garde-fous du Patch 19 bloquent-ils SYSTÉMATIQUEMENT des achats cohérents ?

Rejoue le VRAI moteur de décision (`DecisionEngine.evaluate_entry`, puis `invariants_achat` s'il existe) d'une version du
code (`--racine` : `main` avant correction, ou la branche après correction) sur les MÊMES bougies réelles publiques de
Bitvavo, aux MÊMES heures, pour les mêmes profils et capitaux fictifs. Chaque proposition est classée selon l'étape qui
l'a refusée. `comparer` apparie les deux versions proposition par proposition (marché, heure, stratégie, profil, capital).

Évaluation SANS ÉTAT (portefeuille vide à chaque heure, aucune position, aucune exécution) : les deux versions reçoivent
exactement les mêmes entrées ; seul le code diffère. Rien n'est écrit ailleurs que dans le fichier de sortie.

Deux modes, toujours rapportés SÉPARÉMENT :
- `reel` : le moteur tel qu'il est (seuil t corrigé des tests multiples, identique au moteur en service) ;
- `contrefactuel_t` : LABORATOIRE SEULEMENT. Le seuil t est considéré comme franchi pour toute proposition à espérance
  nette POSITIVE, afin d'observer ce que les garde-fous situés APRÈS le filtre statistique (taille, budget de risque,
  perte au stop, invariants) feraient de candidats cohérents. Aucun seuil n'est modifié dans le moteur ni en service :
  le remplacement est local à ce processus de mesure. Une espérance négative reste refusée.

  python scripts/refus_patch19.py rejouer --racine . --data-root DATA --markets-json m.json --jours 120 --out apres.json
  python scripts/refus_patch19.py rejouer --racine ../main --data-root DATA --markets-json m.json --jours 120 --out avant.json
  python scripts/refus_patch19.py comparer avant.json apres.json --out refus.json
"""
from __future__ import annotations

import argparse
import importlib
import json
import sys
import time
from collections import Counter
from decimal import Decimal
from pathlib import Path
from typing import Any

H = 3_600_000

# Étapes de refus, dans l'ordre du moteur (le dernier motif est celui qui a tranché). Les étapes « P19_* » n'existent
# que dans la version corrigée.
ETAPES: list[tuple[str, tuple[str, ...]]] = [
    ("non_renouvele", ("configuration non renouvelée",)),
    ("historique_insuffisant", ("cycles complets passés (< 20)", "historique insuffisant")),
    ("esperance_negative", ("espérance nette du cycle complet négative",)),
    ("t_sous_seuil", ("avantage net non démontré",)),
    ("regime_baissier", ("régime baissier",)),
    ("risque_profil", ("/100 >",)),
    ("filtre_valide", ("filtre validé",)),
    ("renforcement_perdant", ("renforcement d'une position perdante",)),
    ("objectif_J", ("préfère rester en euros",)),
    ("P19_budget_risque", ("au-dessus du budget de risque",)),
    ("P19_stop_invalide", ("non situé sous le prix d'entrée",)),
    ("P19_perte_au_stop", ("perte estimée au stop",)),
    ("comparateur_attendre", ("comparateur :",)),
]
ORDRE = [e for e, _ in ETAPES] + ["taille_minimum_plafonds", "autre", "P19_invariants", "achat"]


def etape(p: Any) -> str:
    if p.action == "acheter":
        return "achat"
    raisons = [str(r) for r in (p.reasons or [])]
    for r in reversed(raisons):
        for code, frags in ETAPES:
            if any(f in r for f in frags):
                return code
    if raisons:
        return "taille_minimum_plafonds"   # size_buy : montant sous le minimum, plafonds, trésorerie, profondeur
    return "autre"


def _importer(racine: Path) -> dict[str, Any]:
    sys.path.insert(0, str(racine.resolve()))
    for k in [k for k in sys.modules if k == "backend" or k.startswith("backend.")]:
        del sys.modules[k]
    mods = {n: importlib.import_module(n) for n in (
        "backend.core.config", "backend.core.num", "backend.market_data.models", "backend.market_data.universe",
        "backend.portfolio.profils", "backend.portfolio.decision", "backend.strategies.base", "backend.strategies.cycle",
        "backend.data.store")}
    try:
        mods["invariants_achat"] = importlib.import_module("backend.runner").invariants_achat
    except (ImportError, AttributeError):
        mods["invariants_achat"] = None   # version d'avant le Patch 19 : pas d'invariants
    return mods


def rejouer(a: argparse.Namespace) -> int:
    import numpy as np
    import pandas as pd

    t0 = time.time()
    M = _importer(Path(a.racine))
    cfg, num, models, universe = (M["backend.core.config"], M["backend.core.num"], M["backend.market_data.models"],
                                  M["backend.market_data.universe"])
    P, dec, base, cyc = (M["backend.portfolio.profils"], M["backend.portfolio.decision"], M["backend.strategies.base"],
                         M["backend.strategies.cycle"])
    D = num.D
    infos_brutes = {m["market"]: m for m in json.loads(Path(a.markets_json).read_text())}
    store = M["backend.data.store"].CandleStore(a.data_root)
    marches = [m for m in a.markets.split(",") if m in infos_brutes]
    data = {m: store.load_real(m, "1h") for m in marches}
    data = {m: d for m, d in data.items() if len(d) > a.barres + 24}
    infos = {m: models.MarketInfo.from_bitvavo(infos_brutes[m]) for m in data}
    params = cfg.load_strategy_params()
    strategies = base.build_strategies(params)
    fin = min(int(d.index[-1]) for d in data.values()) // H * H
    debut = fin - a.jours * 24 * H
    seuil_t = cyc.seuil_tests_multiples(max(1, len(strategies) * a.marches_moteur))
    profils = [None] + [P.PROFILS[n] for n in P.ORDER]
    capitaux = [Decimal(x) for x in a.capitaux.split(",")]

    vrai_estimer = cyc.estimer
    vrais_t: dict[int, float | None] = {}

    def estimer_contrefactuel(net: Any, k: float = 2.0) -> dict[str, Any]:
        r = dict(vrai_estimer(net, k))
        vrais_t[0] = r.get("t")
        if r.get("moyenne") is not None and r["moyenne"] > 0 and (r.get("t") is None or r["t"] < k):
            r["t"] = k + 0.001
        return r

    lignes: list[list[Any]] = []
    n_appels = 0
    for m, df in data.items():
        # Préfiltre : heures où au moins une stratégie émet un signal d'entrée sur la série complète (les signaux sont
        # causaux ; le moteur recalcule ensuite tout sur la fenêtre tronquée, c'est lui qui décide).
        sigs = np.zeros(len(df), dtype=bool)
        for s in strategies:
            sigs |= np.asarray(s.signals(df).entry, dtype=bool)
        idx = df.index.to_numpy(dtype="int64")
        heures = [int(t) for t, ok in zip(idx, sigs, strict=True) if ok and debut <= t <= fin]
        if a.max_heures:
            heures = heures[-a.max_heures:]
        de = dec.DecisionEngine(strategies, cfg.HardLimits.load(), D("0.0025"), D("0.0015"), params.get("risk_weights"))
        for t in heures:
            w = df.loc[:t].tail(a.barres)
            if len(w) < 250:
                continue
            c = Decimal(str(round(float(w["close"].iloc[-1]), 8)))
            st = universe.MarketState(infos[m], last_price=c, best_bid=c * Decimal("0.9997"), best_ask=c * Decimal("1.0003"))
            for mode in ("reel", "contrefactuel_t"):
                cyc.estimer = estimer_contrefactuel if mode == "contrefactuel_t" else vrai_estimer
                for cap in capitaux:
                    for pr in profils:
                        n_appels += 1
                        props = de.evaluate_entry(infos[m], st, w, cap, cap, D(0), None, D(1_000_000), profil=pr,
                                                  seuil_t=seuil_t)
                        for p in props:
                            if p.strategy == "-":
                                continue
                            e = etape(p)
                            inv = None
                            if e == "achat" and M["invariants_achat"] is not None:
                                inv = M["invariants_achat"](p)
                                if inv:
                                    e = "P19_invariants"
                            d = p.details or {}
                            arrondi = any("porté au" in str(r) for r in p.reasons or [])
                            lignes.append([m, t, p.strategy, pr.nom if pr else "origine", str(cap), mode, e,
                                           float(p.amount_quote or 0), bool(arrondi), d.get("t_statistique"),
                                           d.get("esperance_nette"), d.get("budget_risque_arrondi"),
                                           d.get("minimum_protegeable"), d.get("montant_optimiseur"),
                                           (p.reasons or [""])[-1][:160], inv])
        cyc.estimer = vrai_estimer
        print(f"{m}: {len(heures)} heures avec signal, {len(lignes)} lignes, {time.time() - t0:.0f} s", flush=True)
    cols = ["marche", "ts", "strategie", "profil", "capital", "mode", "etape", "montant", "arrondi_minimum", "t",
            "esperance", "budget_risque", "minimum_protegeable", "montant_optimiseur", "raison", "invariant"]
    out = {"racine": str(a.racine), "version": a.etiquette, "genere": time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime()),
           "periode": {"debut_ms": debut, "fin_ms": fin, "jours": a.jours}, "marches": sorted(data),
           "seuil_t": seuil_t, "barres": a.barres, "capitaux": [str(c) for c in capitaux],
           "profils": ["origine", *P.ORDER], "appels": n_appels, "invariants_disponibles": M["invariants_achat"] is not None,
           "colonnes": cols, "lignes": lignes, "duree_s": round(time.time() - t0, 1)}
    Path(a.out).write_text(json.dumps(out, ensure_ascii=False, default=float))
    del pd
    return 0


def _compte(lignes: list[dict[str, Any]]) -> dict[str, int]:
    c = Counter(x["etape"] for x in lignes)
    return {e: c[e] for e in ORDRE if c[e]}


def comparer(a: argparse.Namespace) -> int:
    av, ap = (json.loads(Path(f).read_text()) for f in (a.avant, a.apres))
    rows = {}
    for nom, src in (("avant", av), ("apres", ap)):
        rows[nom] = {(r[0], r[1], r[2], r[3], r[4], r[5]): dict(zip(src["colonnes"], r, strict=True)) for r in src["lignes"]}
    cles = sorted(set(rows["avant"]) | set(rows["apres"]))
    manquantes = [k for k in cles if k not in rows["avant"] or k not in rows["apres"]]
    res: dict[str, Any] = {"periode": ap["periode"], "marches": ap["marches"], "seuil_t": ap["seuil_t"],
                           "propositions_appariees": len(cles) - len(manquantes), "non_appariees": len(manquantes),
                           "avant": {"racine": av["racine"], "version": av["version"], "duree_s": av["duree_s"]},
                           "apres": {"racine": ap["racine"], "version": ap["version"], "duree_s": ap["duree_s"]},
                           "par_mode": {}}
    for mode in ("reel", "contrefactuel_t"):
        bloc: dict[str, Any] = {}
        for prof in ap["profils"]:
            for cap in ap["capitaux"]:
                ks = [k for k in cles if k[5] == mode and k[3] == prof and k[4] == cap and k not in manquantes]
                A = [rows["avant"][k] for k in ks]
                B = [rows["apres"][k] for k in ks]
                trans = Counter((x["etape"], y["etape"]) for x, y in zip(A, B, strict=True) if x["etape"] != y["etape"])
                achats_av = [x for x in A if x["etape"] == "achat"]
                achats_ap = [y for y in B if y["etape"] == "achat"]
                perdus = [(x, y) for x, y in zip(A, B, strict=True) if x["etape"] == "achat" and y["etape"] != "achat"]
                bloc[f"{prof}|{cap}"] = {
                    "propositions": len(ks), "avant": _compte(A), "apres": _compte(B),
                    "achats_avant": len(achats_av), "achats_apres": len(achats_ap),
                    "achats_avant_arrondis_au_minimum": sum(1 for x in achats_av if x["arrondi_minimum"]),
                    "montant_moyen_avant": round(sum(x["montant"] for x in achats_av) / len(achats_av), 2) if achats_av else None,
                    "montant_moyen_apres": round(sum(y["montant"] for y in achats_ap) / len(achats_ap), 2) if achats_ap else None,
                    "changements": {f"{x} -> {y}": n for (x, y), n in trans.most_common()},
                    "refus_P19": sum(1 for y in B if y["etape"].startswith("P19_")),
                    "exemples_achats_refuses_apres": [
                        {"marche": x["marche"], "ts": x["ts"], "strategie": x["strategie"], "montant_avant": x["montant"],
                         "arrondi_avant": x["arrondi_minimum"], "etape_apres": y["etape"], "raison_apres": y["raison"],
                         "t": y["t"], "esperance": y["esperance"], "budget_risque": y["budget_risque"],
                         "minimum_protegeable": y["minimum_protegeable"], "montant_optimiseur": y["montant_optimiseur"]}
                        for x, y in perdus[:5]]}
        res["par_mode"][mode] = bloc
    # synthèse : signaux et étape de refus, toutes configurations confondues
    synth: dict[str, Any] = {}
    for mode in ("reel", "contrefactuel_t"):
        ks = [k for k in cles if k[5] == mode and k not in manquantes]
        A = [rows["avant"][k] for k in ks]
        B = [rows["apres"][k] for k in ks]
        synth[mode] = {"propositions": len(ks), "avant": _compte(A), "apres": _compte(B),
                       "par_strategie_apres": {s: _compte([y for y in B if y["strategie"] == s])
                                               for s in sorted({y["strategie"] for y in B})}}
    res["synthese"] = synth
    Path(a.out).write_text(json.dumps(res, ensure_ascii=False, indent=1, default=float))
    resume(res)
    return 0


def resume(res: dict[str, Any]) -> None:
    print(f"Période {res['periode']} ; marchés {len(res['marches'])} ; seuil t {res['seuil_t']:.3f} ; "
          f"propositions appariées {res['propositions_appariees']} (non appariées {res['non_appariees']})")
    for mode, s in res["synthese"].items():
        print(f"== {mode} : {s['propositions']} propositions")
        print("   avant :", json.dumps(s["avant"], ensure_ascii=False))
        print("   après :", json.dumps(s["apres"], ensure_ascii=False))
    for mode, bloc in res["par_mode"].items():
        print(f"== {mode} — par profil et capital")
        for cfg, b in bloc.items():
            print(f"  {cfg:>16} : n={b['propositions']:>6} achats {b['achats_avant']:>4} -> {b['achats_apres']:>4} "
                  f"(arrondis avant {b['achats_avant_arrondis_au_minimum']}) refus P19 {b['refus_P19']:>4} "
                  f"montant moyen {b['montant_moyen_avant']} -> {b['montant_moyen_apres']} "
                  f"changements {json.dumps(b['changements'], ensure_ascii=False)}")
            for ex in b["exemples_achats_refuses_apres"][:3]:
                print("      ex.", json.dumps(ex, ensure_ascii=False, default=float))


def main() -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("rejouer")
    r.add_argument("--racine", required=True, help="racine du code à rejouer (nelyqor-trading de main ou de la branche)")
    r.add_argument("--etiquette", default="")
    r.add_argument("--data-root", required=True)
    r.add_argument("--markets-json", required=True, help="réponse publique GET /markets de Bitvavo")
    r.add_argument("--markets", required=True)
    r.add_argument("--jours", type=int, default=120)
    r.add_argument("--barres", type=int, default=3000, help="historique de décision du moteur (HISTORY_BARS)")
    r.add_argument("--marches-moteur", type=int, default=40, help="marchés examinés par cycle (correction du seuil t)")
    r.add_argument("--capitaux", default="100,1000")
    r.add_argument("--max-heures", type=int, default=0)
    r.add_argument("--out", required=True)
    c = sub.add_parser("comparer")
    c.add_argument("avant")
    c.add_argument("apres")
    c.add_argument("--out", required=True)
    a = ap.parse_args()
    return rejouer(a) if a.cmd == "rejouer" else comparer(a)


if __name__ == "__main__":
    raise SystemExit(main())

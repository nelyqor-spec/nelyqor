#!/usr/bin/env python3
"""PATCH 18 (P0) — cycle d'ACHAT du moteur principal contre le VRAI Bitvavo, en SIMULATION ISOLÉE (CI uniquement).

Aucune clé, aucun ordre réel, aucune base de production : base temporaire, portefeuille fictif isolé, exécutions sur le
simulateur local avec les carnets publics réels. Rien n'est forcé dans un portefeuille de production.

1. Moteur RÉEL (`backend.runner.Engine`), univers EUR réel, bougies réelles (historique long compris).
2. Situation proche de celle observée en production : 13 positions ouvertes, ≈ 61 % du capital investi, achetées par le
   pipeline normal (Guardian, plafonds, protection).
3. Plusieurs cycles complets (`Engine.step`) : la décision d'achat tourne-t-elle à chaque cycle ? Aucune erreur ?
   Capital disponible, classement, motifs de refus par catégorie, achats acceptés, âge des données à la soumission.
4. Même décision sous les 4 profils (lecture seule : motifs et contraintes liantes).
5. Test complet de VENTE puis contrôle de l'historique affiché (résultat net = journal comptable).
Code de sortie 1 si la décision ne tourne pas, si une erreur survient ou si l'historique diverge du journal.

  python scripts/verifier_achats_bitvavo.py --cycles 6 --out reports/achats_bitvavo.json
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import sys
import tempfile
import time
import traceback
from collections import Counter
from decimal import Decimal
from pathlib import Path
from typing import Any

os.environ.setdefault("NELYQOR_ROLE", "engine")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.api import historique as H  # noqa: E402
from backend.core.config import Settings  # noqa: E402
from backend.core.num import D  # noqa: E402
from backend.execution.engine import OrderRequest  # noqa: E402
from backend.market_data.bitvavo_rest import BitvavoREST  # noqa: E402
from backend.market_data.universe import check_eligibility  # noqa: E402
from backend.portfolio import profils as P  # noqa: E402
from backend.runner import INTERVAL_MS, Engine  # noqa: E402
from backend.storage.db import Database  # noqa: E402

CAPITAL = D("110")
N_POSITIONS = 13


def categorie(motif: str) -> str:
    """Regroupe les motifs (les nombres varient d'un marché à l'autre)."""
    m = re.sub(r"[-+]?\d+[.,]?\d*", "#", motif)
    return m[:110]


async def charger(eng: Engine, max_tours: int) -> dict[str, Any]:
    """Cycles complets jusqu'à ce que toutes les bougies voulues soient chargées (10 nouveaux marchés par cycle)."""
    tours = 0
    while tours < max_tours:
        tours += 1
        eng.last_decision_ms = 0
        await eng.step()
        now = eng.clock.now_ms()
        el = [m for m, st in eng.states.items() if check_eligibility(st, eng.limits, now,
                                                                     clock_skew_ms=eng.clock_skew_ms).eligible]
        manque = [m for m in el if m not in eng.candles or int(eng.candles[m].index[-1]) + 2 * INTERVAL_MS <= now]
        if not manque:
            break
    return {"tours": tours, "marches": len(eng.states), "bougies": len(eng.candles)}


async def principal(a: argparse.Namespace) -> int:
    tmp = Path(tempfile.mkdtemp(prefix="nelyqor-achats-"))
    (tmp / "secrets").mkdir()
    s = Settings(db_path=tmp / "e.db", role="engine", secrets_dir=tmp / "secrets", real_trading_server_flag=False,
                 initial_capital_eur=CAPITAL)
    if a.faux:   # essai LOCAL du script seulement (données synthétiques des tests), jamais en CI
        from backend.core.clock import FakeClock
        from tests.fake_bitvavo import FakePublic
        horloge = FakeClock(int(time.time() * 1000))
        rest: Any = FakePublic(horloge)
        rest.aclose = lambda: asyncio.sleep(0)
        eng = Engine(s, Database(s.db_path), rest, horloge)
    else:
        rest = BitvavoREST()
        eng = Engine(s, Database(s.db_path), rest)
    eng.start()
    assert eng.real_exec is None and eng.real_exchange is None, "simulation isolée seulement"
    db = eng.db
    res: dict[str, Any] = {"capital_fictif": str(CAPITAL), "anomalies": [], "profil": eng.profile().nom}
    t0 = time.monotonic()
    try:
        res["chargement"] = await charger(eng, a.max_tours)
        res["chargement"]["duree_s"] = round(time.monotonic() - t0)
        assert eng.exec is not None and eng.exec.mode == "simulation" and eng.real_exec is None
        # ---------------- 13 positions ≈ 61 % par le pipeline normal (Guardian, plafonds, protections)
        await eng.refresh_tickers()
        px = eng.prices_eur()
        now = eng.clock.now_ms()
        liquides = sorted((m for m, st in eng.states.items()
                           if check_eligibility(st, eng.limits, now, clock_skew_ms=eng.clock_skew_ms).eligible),
                          key=lambda m: -float(eng.states[m].quote_volume_24h or 0))
        montant = (CAPITAL * D("0.61") / N_POSITIONS).quantize(D("0.01"))
        ouvertes = []
        for mk in liquides:
            if len(ouvertes) >= N_POSITIONS:
                break
            st = eng.states[mk]
            if montant < st.info.min_order_quote:
                continue
            led = eng._ledger("simulation")
            cash = led.s.cash.get("EUR", D(0))
            eq = led.value_eur(eng.prices_eur())
            chk = eng._check(st, "buy", montant, True, eq, cash, eng._exposure("simulation", px) + montant, "simulation")
            r = await eng.exec.submit(OrderRequest(mk, "buy", "market", amount_quote=montant, strategy="preparation_essai",
                                                   check=chk, purpose="entree"), cash)
            if r.accepted:
                ouvertes.append(mk)
        eng.last_decision_ms = 0
        await eng.step()                                         # protections posées par le cycle normal
        led = eng._ledger("simulation")
        eq = led.value_eur(eng.prices_eur())
        expo = eng._exposure("simulation", eng.prices_eur())
        prot = db.kv_get("protections_simulation", {}) or {}
        res["portefeuille_initial"] = {"positions": len(eng.held_positions("simulation")), "marches": ouvertes,
                                       "valeur_eur": round(float(eq), 2), "investi_pct": round(float(expo / eq * 100), 2),
                                       "tresorerie_eur": round(float(led.s.cash.get("EUR", 0)), 2),
                                       "protegees": sum(1 for x in prot.values() if x.get("protege"))}
        if len(ouvertes) < N_POSITIONS:
            res["anomalies"].append(f"seulement {len(ouvertes)} positions ouvertes sur {N_POSITIONS}")
        # ---------------- cycles complets observés
        ages: list[int] = []
        orig_check = eng._check

        def check_mesure(st: Any, side: str, *x: Any, **k: Any) -> Any:
            c = orig_check(st, side, *x, **k)
            if side == "buy" and x and x[1]:      # entrée
                ages.append(int(c.data_age_ms))
            return c

        eng._check = check_mesure  # type: ignore[method-assign]
        cycles = []
        for i in range(a.cycles):
            n0 = eng.cycles_decision
            d0 = db.one("SELECT COUNT(*) n FROM decisions")["n"]
            eng.last_decision_ms = 0
            t = time.monotonic()
            err = None
            try:
                await eng.step()
            except Exception as e:  # noqa: BLE001
                err = f"{type(e).__name__}: {str(e)[:200]}"
                res["anomalies"].append(f"cycle {i + 1} : erreur {err}")
                traceback.print_exc()
            sc = (db.kv_get("scanner") or {}).get("rows", [])
            motifs: Counter[str] = Counter()
            for row in sc:
                if not row.get("eligible"):
                    for m in row.get("reasons") or ["non éligible"]:
                        motifs["inéligible : " + categorie(m)] += 1
                for p in row.get("propositions") or []:
                    if p["action"] != "acheter":
                        motifs[categorie((p.get("reasons") or ["?"])[-1])] += 1
            reel = db.q("SELECT market, accepted, reasons FROM decisions WHERE rowid > ? AND hypothetical=0 AND "
                        "action='acheter'", (d0,))
            led = eng._ledger("simulation")
            eq = led.value_eur(eng.prices_eur())
            expo = eng._exposure("simulation", eng.prices_eur())
            cash = led.s.cash.get("EUR", D(0))
            hb = db.kv_get("engine_heartbeat") or {}
            cycles.append({
                "decision_executee": eng.cycles_decision == n0 + 1, "erreur": err, "duree_s": round(time.monotonic() - t, 1),
                "marches_analyses": len(sc), "eligibles": sum(1 for r in sc if r.get("eligible")),
                "signaux": sum(1 for r in sc for p in r.get("propositions") or [] if p.get("strategy") not in (None, "-")),
                "propositions_achat": sum(1 for r in sc for p in r.get("propositions") or [] if p["action"] == "acheter"),
                "achats_acceptes": [x["market"] for x in reel if x["accepted"]],
                "achats_refuses_guardian": [{"marche": x["market"], "motifs": json.loads(x["reasons"])[-3:]}
                                            for x in reel if not x["accepted"]][:10],
                "motifs_principaux": motifs.most_common(12),
                "capital": {"valeur": round(float(eq), 2), "investi_pct": round(float(expo / eq * 100), 2),
                            "tresorerie": round(float(cash), 2),
                            "disponible_apres_reserve": round(float(cash - eq * eng.limits.min_reserve_fraction), 2)},
                "duree_decision_s": round(int(hb.get("duree_decide_ms") or 0) / 1000, 1),
                "erreurs_isolees": hb.get("erreurs_isolees"), "guardian": eng.guardian.state.value})
            if eng.cycles_decision != n0 + 1:
                res["anomalies"].append(f"cycle {i + 1} : la décision d'achat n'a PAS été exécutée")
            if i + 1 < a.cycles:
                await asyncio.sleep(a.pause_s)
        res["cycles"] = cycles
        res["age_donnees_a_la_soumission_ms"] = {"n": len(ages), "max": max(ages) if ages else None,
                                                 "seuil": eng.limits.max_stale_ms}
        eng._check = orig_check  # type: ignore[method-assign]
        # ---------------- même décision sous les 4 profils (lecture seule)
        profils = {}
        from backend.strategies.cycle import seuil_tests_multiples
        seuil = seuil_tests_multiples(max(1, len(eng.decider.strategies) * len(eng.states)))
        for nom in P.ORDER:
            pr = P.PROFILS[nom]
            await eng.refresh_tickers()                          # prix frais pour chaque profil (sinon : inéligibles)
            led = eng._ledger("simulation")
            px = eng.prices_eur()
            eq, cash = led.value_eur(px), led.s.cash.get("EUR", D(0))
            held = eng.held_positions("simulation")
            c = Counter()
            achats = []
            for mk, st in eng.states.items():
                df = eng.candles.get(mk)
                if df is None or not check_eligibility(st, eng.limits, eng.clock.now_ms(),
                                                       clock_skew_ms=eng.clock_skew_ms).eligible:
                    continue
                try:
                    props = eng.decider.evaluate_entry(st.info, st, df, eq, cash, eng._exposure("simulation", px),
                                                       held.get(mk), D(0) if eng.paper is None or mk not in eng.paper.books
                                                       else eng.paper.books[mk].depth_quote("asks", D(50)),
                                                       profil=pr, seuil_t=seuil)
                except Exception as e:  # noqa: BLE001
                    c[f"ERREUR {type(e).__name__}"] += 1
                    continue
                for p in props:
                    if p.action == "acheter":
                        achats.append({"marche": mk, "strategie": p.strategy, "montant": str(p.amount_quote)})
                    else:
                        c[categorie((p.reasons or ["?"])[-1])] += 1
            profils[nom] = {"achats_proposes": achats[:10], "n_achats": len(achats), "motifs": c.most_common(8),
                            "marches_evalues": sum(c.values()) + len(achats), "seuil_t_corrige": round(seuil, 2)}
        res["profils_lecture_seule"] = profils
        # ---------------- test complet de VENTE + historique affiché
        # achat dédié de 15 € sur le marché le plus liquide (les positions de ≈ 5 € peuvent passer sous le minimum de
        # vente de Bitvavo après une baisse : c'est un autre sujet, signalé par le moteur comme « non protégeable »)
        mk = next((m for m in liquides if m not in ouvertes), None)
        if mk:
            await eng.refresh_tickers()
            led = eng._ledger("simulation")
            st = eng.states[mk]
            cash = led.s.cash.get("EUR", D(0))
            eq = led.value_eur(eng.prices_eur())
            chk = eng._check(st, "buy", D(15), True, eq, cash, eng._exposure("simulation", eng.prices_eur()) + D(15),
                             "simulation")
            ra = await eng.exec.submit(OrderRequest(mk, "buy", "market", amount_quote=D(15), strategy="essai_achat_vente",
                                                    check=chk, purpose="entree"), cash)
            res["achat_test"] = {"marche": mk, "accepte": ra.accepted, "motifs": ra.reasons[:4]}
            if not ra.accepted:
                res["anomalies"].append(f"achat de test refusé : {ra.reasons[:3]}")
            eng.last_decision_ms = 0
            await eng.step()                                     # protection posée par le cycle normal
            res["achat_test"]["protege"] = bool(((db.kv_get("protections_simulation") or {}).get(mk) or {}).get("protege"))
            await eng.refresh_tickers()
            led = eng._ledger("simulation")
            status, ok, motifs_v = await eng._protective_exit(eng.exec, mk, st, "preparation_essai", "sortie",
                                                              led.value_eur(eng.prices_eur()),
                                                              led.s.cash.get("EUR", D(0)), D(0))
            pos = [p for p in H.principal(db, "simulation") if p["marche"] == mk]
            ach = db.q("SELECT amount, price, fee_eur FROM fills WHERE mode='simulation' AND market=? AND side='buy'", (mk,))
            ven = db.q("SELECT amount, price, fee_eur FROM fills WHERE mode='simulation' AND market=? AND side='sell'", (mk,))
            net = (sum((D(v["amount"]) * D(v["price"]) - D(v["fee_eur"]) for v in ven), Decimal(0))
                   - sum((D(x["amount"]) * D(x["price"]) + D(x["fee_eur"]) for x in ach), Decimal(0)))
            vendu = pos and pos[-1]["statut"] == "vendu"
            ecart = abs(D(pos[-1]["resultat_net_eur"]) - net) if vendu and pos[-1].get("resultat_net_eur") else None
            res["vente"] = {"marche": mk, "statut": status, "acceptee": ok, "motifs": motifs_v[:4],
                            "historique_statut": pos[-1]["statut"] if pos else None,
                            "resultat_historique_eur": pos[-1].get("resultat_net_eur") if pos else None,
                            "resultat_journal_eur": str(round(net, 6)), "ecart_eur": str(ecart) if ecart is not None else None,
                            "encore_detenue": mk in eng.held_positions("simulation")}
            if not ok or not vendu or ecart is None or ecart > D("0.0001"):
                res["anomalies"].append("vente ou historique incorrects")
            res["bilan_affiche"] = H.bilan([p for p in H.principal(db, "simulation") if p["statut"] == "vendu"])
    finally:
        await rest.aclose()
    res["duree_s"] = round(time.monotonic() - t0)
    txt = json.dumps(res, ensure_ascii=False, indent=1, default=str)
    print(txt)
    if a.out:
        Path(a.out).parent.mkdir(parents=True, exist_ok=True)
        Path(a.out).write_text(txt)
    ok = not res["anomalies"]
    print("CYCLE D'ACHAT", "DEMONTRE" if ok else "NON DEMONTRE")
    return 0 if ok else 1


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cycles", type=int, default=6)
    ap.add_argument("--pause-s", type=float, default=20)
    ap.add_argument("--max-tours", type=int, default=10)
    ap.add_argument("--out", default="")
    ap.add_argument("--faux", action="store_true", help="essai local du script (données synthétiques)")
    return asyncio.run(principal(ap.parse_args()))


if __name__ == "__main__":
    raise SystemExit(main())

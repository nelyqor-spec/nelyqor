#!/usr/bin/env python3
"""PATCH 30 — bilan de DÉMONSTRATION (mode démo de l'application, captures, exemple d'export du rapport).

Le journal est FICTIF, écrit à la main dans une base jetable, puis passé dans le VRAI code du bilan et du dossier vidéo
(``backend/bilan``). Il ne décrit aucune journée réelle du robot : chaque sortie porte la mention « DÉMONSTRATION ».

  python scripts/generer_demo_bilan.py --json frontend/demo_bilan.json --export reports/patch30/exemple_export
"""
from __future__ import annotations

import argparse
import json
import sys
import tempfile
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.bilan import quotidien as BQ  # noqa: E402
from backend.bilan import video as V  # noqa: E402
from backend.storage.db import Database  # noqa: E402

P = ZoneInfo("Europe/Paris")
JOUR = "2026-12-11"


def ms(h: int, m: int = 0, jour: str = JOUR) -> int:
    y, mo, d = map(int, jour.split("-"))
    return int(datetime(y, mo, d, h, m, tzinfo=P).timestamp() * 1000)


def journal(db: Database) -> None:
    def fill(fid, ts, mk, side, q, px, intent, strat, otype="market"):
        fee = round(q * px * 0.0025, 6)
        db.exec("INSERT OR IGNORE INTO intents(id,ts,mode,market,side,order_type,strategy,status,details) VALUES(?,?,?,?,?,?,?,?,?)",
                (intent, ts, "simulation", mk, side, otype, strat, "filled", "{}"))
        db.exec("INSERT INTO fills(id,intent_id,ts,market,side,amount,price,fee,fee_currency,fee_eur,taker,mode) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)", (fid, intent, ts, mk, side, str(q), str(px), str(fee), "EUR", str(fee), 1,
                                                    "simulation"))
        return fee

    eq = 500.0
    db.exec("INSERT INTO equity_snapshots VALUES(?,?,?,?,?)", (ms(0) - 60_000, "simulation", "500", "500", "0"))
    ops = [("PORTAL-EUR", "momentum_court", 9, 5, 2500, 0.0200, 13, 40, 0.0216, 0.124, "a1"),
           ("SOL-EUR", "pro_cassure", 10, 20, 0.5, 120.0, 12, 5, 121.9, 0.031, "a2"),
           ("ADA-EUR", "pro_cassure", 14, 0, 80, 0.62, 15, 10, 0.601, 0.002, "a3")]
    suivis = []
    for i, (mk, st, h1, m1, q, pa, h2, m2, pv, gmax, iid) in enumerate(ops):
        f1 = fill(f"b{i}", ms(h1, m1), mk, "buy", q, pa, iid, st)
        f2 = fill(f"s{i}", ms(h2, m2), mk, "sell", q, pv, f"v{i}", st, "stopLoss" if i else "market")
        eq += q * (pv - pa) - f1 - f2
        db.exec("INSERT OR REPLACE INTO equity_snapshots VALUES(?,?,?,?,?)", (ms(h2, m2), "simulation", str(eq), str(eq), "0"))
        suivis.append({"marche": mk, "intent_achat": iid, "gain_max_net": gmax, "gain_max_brut": gmax + 0.005,
                       "baisse_max": -0.006, "seuil": pa * 1.01 if gmax > 0.02 else None,
                       "historique": [{"ts": ms(h1, m1 + 30), "seuil": pa * 1.01}] if gmax > 0.02 else []})
        db.exec("INSERT INTO decisions(id,ts,mode,market,strategy,action,accepted,reasons,details,hypothetical) "
                "VALUES(?,?,?,?,?,?,?,?,?,0)", (f"d{i}", ms(h1, m1) - 4000, "simulation", mk, st, "acheter", 1,
                                                json.dumps(["signal confirmé (démonstration)"]),
                                                json.dumps({"intent_id": iid})))
    for k in range(9):
        db.exec("INSERT INTO decisions(id,ts,mode,market,strategy,action,accepted,reasons,details,hypothetical) "
                "VALUES(?,?,?,?,?,?,?,?,?,0)", (f"r{k}", ms(8 + k), "simulation", "DOGE-EUR", "pro_cassure", "acheter", 0,
                                                json.dumps(["espérance nette négative démontrée"]), "{}"))
    db.kv_set("suivis_securisation_simulation", suivis, 0)
    db.kv_set("analyses_quotidiennes_simulation", {JOUR: {"marches": 312}}, 0)
    db.kv_set("nouveau_depart", {"capital_eur": "500", "ts_ms": ms(12, 0, "2026-12-01")}, 0)
    db.kv_set("positions_ouvertures", [
        {"mode": "simulation", "marche": "PORTAL-EUR", "intent_id": "a1", "ts": ms(9, 5) - 4000,
         "raisons": ["accélération du volume (démonstration)"], "details": {"objectifs": {"favorable": 0.02}}}], 0)
    db.exec("INSERT INTO equity_snapshots VALUES(?,?,?,?,?)", (ms(23, 59), "simulation", str(eq), str(eq), "0"))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--json")
    ap.add_argument("--export")
    a = ap.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        db = Database(Path(tmp) / "demo.db")
        journal(db)
        b = BQ.calculer(db, "simulation", JOUR, ms(0) + 30 * 3_600_000)
        db.close()
    b["demonstration"] = "DÉMONSTRATION — journal fictif, aucune transaction réelle"
    exp = V.export(b)
    if a.json:
        resume = {"jour": JOUR, "statut": "final", "performance_eur": b["finances"]["performance_eur"],
                  "performance_pct": b["finances"]["performance_pct"], "achats": b["activite"]["achats"],
                  "ventes": b["activite"]["ventes"], "operations": len(b["operations"])}
        Path(a.json).write_text(json.dumps({"liste": {"provisoire": None, "finaux": [resume], "capital": "FICTIF"},
                                            "jour": {"bilan": b, "dossier_video": exp["dossier"],
                                                     "fichiers": exp["fichiers"]}}, ensure_ascii=False))
    if a.export:
        d = Path(a.export)
        d.mkdir(parents=True, exist_ok=True)
        for nom, txt in exp["fichiers"].items():
            (d / nom).write_text(txt)
    print(json.dumps(b["finances"], ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

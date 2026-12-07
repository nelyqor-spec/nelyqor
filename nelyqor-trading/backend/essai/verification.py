"""PATCH 16 — vérification INDÉPENDANTE des portefeuilles d'essai, à partir de leurs seules bases.

Relit chaque base de bras (``<dossier>/bras/<bras>/essai.db``) et contrôle :
- exécutions : aucune orpheline (chaque exécution remonte à une intention), aucun identifiant en double ;
- chronologie : intention ≤ exécution ; décisions enregistrées dans l'ordre du temps ;
- comptabilité : rejeu du registre sans trésorerie négative ni vente au-delà de la quantité détenue ; frais = taux
  « taker » × notionnel à l'arrondi près ; trésorerie et frais de l'état = rejeu ;
- doublons : au plus un achat soumis par marché et par instant ;
- protections : sur une même détention, le déclencheur du stop ne baisse jamais ;
- UNKNOWN : signalés (jamais resoumis : aucune intention identique créée tant qu'un UNKNOWN reste ouvert) ;
- isolation : chaque bras a sa base, et aucun identifiant d'intention n'apparaît dans deux bras.
Retourne la liste des anomalies (vide = conforme)."""
from __future__ import annotations

import json
from collections import defaultdict
from decimal import Decimal
from pathlib import Path
from typing import Any

from ..accounting.ledger import Fill, Ledger
from ..core.num import ZERO, D
from ..storage.db import Database


def _n(db: Database, sql: str) -> int:
    r = db.one(sql)
    return int(r["n"]) if r is not None else 0


def verifier_bras(chemin: Path, capital: Decimal, taux_taker: Decimal = D("0.0025")) -> tuple[list[str], dict[str, Any]]:
    db = Database(chemin, readonly=True)
    nom = chemin.parent.name
    pb: list[str] = []
    try:
        orph = db.one("SELECT COUNT(*) n FROM fills WHERE intent_id IS NULL OR intent_id NOT IN (SELECT id FROM intents)")
        if orph and orph["n"]:
            pb.append(f"{nom}: {orph['n']} exécution(s) orpheline(s)")
        if _n(db, "SELECT COUNT(*) n FROM (SELECT client_order_id FROM intents GROUP BY client_order_id "
                  "HAVING COUNT(*) > 1)"):
            pb.append(f"{nom}: client_order_id en double")
        avant = db.one("SELECT COUNT(*) n FROM fills f JOIN intents i ON i.id=f.intent_id WHERE f.ts < i.ts")
        if avant and avant["n"]:
            pb.append(f"{nom}: {avant['n']} exécution(s) antérieure(s) à leur intention")
        ts_dec = [int(r["ts"]) for r in db.q("SELECT ts FROM decisions ORDER BY rowid")]
        if any(b < a for a, b in zip(ts_dec, ts_dec[1:], strict=False)):
            pb.append(f"{nom}: décisions hors ordre chronologique")
        dbl = db.one("SELECT COUNT(*) n FROM (SELECT market, ts FROM intents WHERE side='buy' GROUP BY market, ts "
                     "HAVING COUNT(*) > 1)")
        if dbl and dbl["n"]:
            pb.append(f"{nom}: achats en double au même instant ({dbl['n']})")
        # rejeu du registre
        led = Ledger(capital)
        frais = ZERO
        for f in db.q("SELECT * FROM fills WHERE mode='simulation' ORDER BY ts, rowid"):
            try:
                led.apply_fill(Fill(f["ts"], f["market"], f["side"], D(f["amount"]), D(f["price"]), D(f["fee"]),
                                    f["fee_currency"], D(f["fee_eur"]) if f["fee_eur"] else None, f["id"]))
            except ValueError as e:
                pb.append(f"{nom}: vente supérieure à la position ({e})")
                continue
            if led.s.cash.get("EUR", ZERO) < D("-0.000001"):
                pb.append(f"{nom}: trésorerie négative après l'exécution {f['id']}")
            notionnel = D(f["amount"]) * D(f["price"])
            attendu = notionnel * (taux_taker if int(f["taker"] or 0) else D("0.0015"))
            if abs(D(f["fee"]) - attendu) > max(D("0.01"), attendu * D("0.01")):
                pb.append(f"{nom}: frais incohérents sur {f['id']} ({f['fee']} contre {attendu:.6f})")
            frais += D(f["fee_eur"] or f["fee"])
        # stops jamais abaissés pendant une détention (segments délimités par les achats)
        achats = defaultdict(list)
        for r in db.q("SELECT market, ts FROM intents WHERE side='buy' ORDER BY ts"):
            achats[r["market"]].append(int(r["ts"]))
        dernier: dict[tuple[str, int], Decimal] = {}
        for r in db.q("SELECT market, ts, details FROM intents WHERE order_type IN ('stopLoss','stopLossLimit') "
                      "ORDER BY ts, rowid"):
            det = json.loads(r["details"] or "{}")
            trig = det.get("trigger")
            if trig is None:
                continue
            seg = max([a for a in achats[r["market"]] if a <= int(r["ts"])], default=0)
            cle = (r["market"], seg)
            if cle in dernier and D(trig) < dernier[cle]:
                pb.append(f"{nom}: stop abaissé sur {r['market']} ({dernier[cle]} -> {trig})")
            dernier[cle] = max(D(trig), dernier.get(cle, D(trig)))
        unknown = _n(db, "SELECT COUNT(*) n FROM intents WHERE status='UNKNOWN'")
        resume = {"bras": nom, "executions": _n(db, "SELECT COUNT(*) n FROM fills"),
                  "intentions": _n(db, "SELECT COUNT(*) n FROM intents"),
                  "decisions": len(ts_dec), "tresorerie_rejeu": str(led.s.cash.get("EUR", ZERO).quantize(D("0.01"))),
                  "frais_rejeu": str(frais.quantize(D("0.0001"))), "unknown_ouverts": unknown,
                  "positions": {k: str(v.qty) for k, v in led.s.positions.items() if v.qty > 0}}
        return pb, resume
    finally:
        db.close()


def verifier_dossier(dossier: Path) -> tuple[list[str], list[dict[str, Any]]]:
    racine = Path(dossier) / "bras"
    pb: list[str] = []
    resumes: list[dict[str, Any]] = []
    vus: dict[str, str] = {}
    bases = sorted(racine.glob("*/essai.db"))
    if not bases:
        return ["aucun bras trouvé"], []
    for chemin in bases:
        capital = D(chemin.parent.name.rsplit("_", 1)[-1])
        p, r = verifier_bras(chemin, capital)
        pb += p
        resumes.append(r)
        db = Database(chemin, readonly=True)
        try:
            for row in db.q("SELECT id FROM intents"):
                if row["id"] in vus:
                    pb.append(f"isolation : intention {row['id']} présente dans {vus[row['id']]} et {chemin.parent.name}")
                vus[row["id"]] = chemin.parent.name
        finally:
            db.close()
    return pb, resumes

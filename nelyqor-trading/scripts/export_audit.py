#!/usr/bin/env python3
"""PATCH 15 — export des données d'AUDIT du robot (lecture seule, bibliothèque standard, AUCUN secret).

À lancer sur le serveur, depuis le dossier du dépôt (le script peut aussi être collé tel quel) :
    docker compose exec -T engine python - < scripts/export_audit.py > ~/nelyqor_audit.json.gz

Contenu : exécutions, ordres, décisions (14 derniers jours + toutes les décisions acceptées), opportunités et décisions
des portefeuilles virtuels, valeurs du capital, bougies des marchés négociés, apprentissage, actualités récentes,
état des observateurs. JAMAIS : clés d'API (fichiers secrets, absents de la base), commandes signées, journal d'accès
(adresses IP), notifications, clés d'accès Face ID, nonces. La base est ouverte en lecture seule.
"""
from __future__ import annotations

import gzip
import json
import os
import sqlite3
import sys
import time

DB = os.environ.get("NELYQOR_DB_PATH", "/engine/engine.db")
JOURS = int(os.environ.get("NELYQOR_AUDIT_JOURS", "14"))
KV_EXCLUS = {"passkeys", "used_command_nonces", "maj_demande", "acceptance_proof_check", "hard_limits_sha"}
KV_MOTS_EXCLUS = ("secret", "token", "password", "nonce", "cle_", "key", "push", "session", "signature")


def main() -> int:
    cx = sqlite3.connect(f"file:{DB}?mode=ro", uri=True, timeout=30)
    cx.row_factory = sqlite3.Row
    now = int(time.time() * 1000)
    depuis = now - JOURS * 86_400_000

    def q(sql: str, *a: object) -> list[dict]:
        try:
            return [dict(r) for r in cx.execute(sql, a)]
        except sqlite3.OperationalError as e:   # table absente sur une version ancienne : signalé, jamais inventé
            return [{"_erreur": str(e)}]

    marches = [r["market"] for r in q("SELECT DISTINCT market FROM fills") if "market" in r]
    marches += [r["marche"] for r in q("SELECT DISTINCT marche FROM opportunites WHERE ts >= ?", depuis) if r.get("marche")]
    marches = sorted(set(marches))
    ph = ",".join("?" * len(marches)) or "''"
    kv = {}
    for r in q("SELECT k, v, updated_ms FROM kv"):
        k = r.get("k", "")
        if k in KV_EXCLUS or any(m in k.lower() for m in KV_MOTS_EXCLUS):
            continue
        try:
            kv[k] = {"v": json.loads(r["v"]), "maj_ms": r["updated_ms"]}
        except (TypeError, ValueError):
            kv[k] = {"v": r["v"], "maj_ms": r["updated_ms"]}
    out = {
        "format": "nelyqor-audit-1", "genere_ms": now, "depuis_ms": depuis, "jours": JOURS,
        "fills": q("SELECT * FROM fills ORDER BY ts"),
        "intents": q("SELECT * FROM intents WHERE ts >= ? OR id IN (SELECT intent_id FROM fills) ORDER BY ts", depuis),
        "decisions": q("SELECT * FROM decisions WHERE ts >= ? OR accepted=1 ORDER BY ts", depuis),
        "opportunites": q("SELECT * FROM opportunites WHERE ts >= ? OR origine LIKE 'adaptatif/%' ORDER BY ts", depuis),
        "equity_snapshots": q("SELECT * FROM equity_snapshots WHERE ts >= ? ORDER BY ts", depuis),
        "external_flows": q("SELECT * FROM external_flows ORDER BY ts"),
        "predictions": q("SELECT * FROM predictions WHERE ts >= ? ORDER BY ts", depuis),
        "apprentissage": q("SELECT * FROM apprentissage ORDER BY ts"),
        "experiments": q("SELECT * FROM experiments ORDER BY ts"),
        "model_registry": q("SELECT * FROM model_registry"),
        "incidents": q("SELECT * FROM incidents WHERE ts >= ? ORDER BY ts", depuis),
        "external_items": q("SELECT * FROM external_items WHERE ts >= ? ORDER BY ts", depuis),
        "markets": q("SELECT * FROM markets"),
        "candles": q(f"SELECT * FROM candles WHERE market IN ({ph}) AND ts >= ? ORDER BY market, interval, ts",  # noqa: S608
                     *marches, depuis - 30 * 86_400_000),
        "kv": kv,
    }
    out["resume"] = {k: len(v) for k, v in out.items() if isinstance(v, list)}
    sys.stdout.buffer.write(gzip.compress(json.dumps(out, ensure_ascii=False, separators=(",", ":")).encode()))
    print(f"export terminé : {json.dumps(out['resume'])}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

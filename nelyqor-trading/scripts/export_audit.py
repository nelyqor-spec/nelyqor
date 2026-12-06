#!/usr/bin/env python3
"""PATCH 15 — export des données d'AUDIT du robot : lecture seule, bibliothèque standard, LISTE BLANCHE.

À lancer sur le serveur, depuis le dossier du dépôt (le script peut aussi être collé tel quel) :
    docker compose exec -T engine python - < scripts/export_audit.py > ~/nelyqor_audit.json.gz

Seules les tables, colonnes et clés listées ci-dessous sont exportées, toutes utiles à l'analyse financière. Les objets
JSON imbriqués sont nettoyés récursivement : toute clé d'authentification, de signature, d'identifiant d'ordre ou de
session est retirée, et toute longue chaîne d'aspect cryptographique est masquée. Jamais exportés : commandes signées,
journal d'accès (adresses IP), notifications, clés d'accès Face ID, nonces, identifiants d'ordres de l'échange.
L'export est un INSTANTANÉ COHÉRENT : toutes les lectures ont lieu dans une seule transaction en lecture seule.
"""
from __future__ import annotations

import gzip
import json
import os
import re
import sqlite3
import sys
import time
from typing import Any

DB = os.environ.get("NELYQOR_DB_PATH", "/engine/engine.db")
JOURS = int(os.environ.get("NELYQOR_AUDIT_JOURS", "30"))

# table -> (colonnes autorisées, colonnes JSON à nettoyer)
TABLES: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    "fills": (("id", "intent_id", "ts", "market", "side", "amount", "price", "fee", "fee_currency", "fee_eur", "taker",
               "mode"), ()),
    "intents": (("id", "ts", "mode", "market", "side", "order_type", "amount", "amount_quote", "price", "post_only",
                 "strategy", "status", "updated_ms"), ()),
    "decisions": (("id", "ts", "mode", "market", "strategy", "action", "accepted", "reasons", "details", "hypothetical"),
                  ("reasons", "details")),
    "opportunites": (("id", "ts", "marche", "origine", "statut", "mode", "score", "conditions", "raisons", "prix_entree",
                      "prix_sortie", "quantite", "frais_eur", "resultat_eur", "execution", "maj_ms"),
                     ("conditions", "raisons", "execution")),
    "equity_snapshots": (("ts", "mode", "equity_eur", "cash_eur", "positions_eur"), ()),
    "external_flows": (("id", "ts", "mode", "kind", "symbol", "amount", "value_eur", "identified"), ()),
    "apprentissage": (("id", "source", "cle", "marche", "ts", "resultat", "details"), ("details",)),
    "incidents": (("id", "ts", "severity", "kind", "message", "resolved_ms"), ()),
    "markets": (("market", "base", "quote", "status", "first_seen_ms", "last_seen_ms", "delisted_ms"), ()),
    "candles": (("market", "interval", "ts", "open", "high", "low", "close", "volume", "source"), ()),
    "predictions": (("id", "ts", "market", "horizon", "model", "model_version", "value", "calibrated", "realized",
                     "realized_ts"), ()),
    "external_items": (("id", "source", "kind", "published_ms", "available_ms", "value", "credibility"), ("value",)),
}
KV_AUTORISEES = {"engine_heartbeat", "profil_strategie", "profil_historique", "positions_ouvertures", "position_meta_simulation",
                 "observateurs_etat", "archive_adaptatifs", "archive_adaptatifs_statut", "bilan_simulation",
                 "strategy_params_version", "filtres_actifs_simulation", "apprentissage_propositions", "retour_experience",
                 "evenementiel_etat", "scanner", "robot_explication", "prix_direct", "radar_mode", "protections_simulation",
                 "realloc_simulation_affichage", "adaptatif_courbes"}
KV_PREFIXES = ("graphique_",)                       # bougies fines publiées pour les positions détenues
KV_SOUS_CLES = {"haute_frequence": ("adaptatif",)}  # seulement la partie utile d'une grande clé
CLES_INTERDITES = re.compile(r"(secret|token|password|passe|signature|sig_|nonce|credential|assertion|autorisation|session|"
                             r"csrf|cookie|^ip$|_ip$|iban|api_?key|private|privee|client_order|exchange_order|operator)",
                             re.IGNORECASE)
MOTIFS_VENTE_PAPIER = ("sortie", "stop", "take_profit", "liquidation", "recuperation")
JETON = re.compile(r"^[A-Za-z0-9+/=_\-]{40,}$")    # longue chaîne d'aspect cryptographique


def nettoyer(v: Any) -> Any:
    """Nettoyage RÉCURSIF des JSON imbriqués : clés sensibles retirées, jetons masqués."""
    if isinstance(v, dict):
        return {k: nettoyer(x) for k, x in v.items() if not CLES_INTERDITES.search(str(k))}
    if isinstance(v, list):
        return [nettoyer(x) for x in v]
    if isinstance(v, str) and JETON.match(v) and not v.replace(".", "").isdigit():
        return "[masqué]"
    return v


def main() -> int:
    cx = sqlite3.connect(f"file:{DB}?mode=ro", uri=True, timeout=30, isolation_level=None)
    cx.row_factory = sqlite3.Row
    now = int(time.time() * 1000)
    depuis = now - JOURS * 86_400_000
    cx.execute("BEGIN")                 # instantané cohérent : une seule transaction de lecture
    try:
        def q(table: str, where: str = "", *a: object) -> list[dict[str, Any]]:
            cols, js = TABLES[table]
            exist = {r[1] for r in cx.execute(f"PRAGMA table_info({table})")}  # noqa: S608 — noms de la liste blanche
            sel = [c for c in cols if c in exist]
            if not sel:
                return []
            if table == "intents" and {"details", "mode", "side"} <= exist:
                # Ne lire que le code structuré du motif, pas le JSON ni les erreurs ou signatures.
                sel.append(
                    "CASE WHEN mode='simulation' AND side='sell' AND json_valid(details)"
                    " THEN json_extract(details,'$.purpose') ELSE NULL END AS _purpose"
                )
            out = []
            for r in cx.execute(f"SELECT {','.join(sel)} FROM {table} {where}", a):  # noqa: S608
                d = dict(r)
                purpose = d.pop("_purpose", None)
                if purpose in MOTIFS_VENTE_PAPIER:
                    d["motif_intention"] = purpose
                for c in js:
                    if d.get(c) is not None:
                        try:
                            d[c] = nettoyer(json.loads(d[c]))
                        except (TypeError, ValueError):
                            d[c] = nettoyer(d[c])
                out.append(d)
            return out

        marches = sorted({r["market"] for r in cx.execute("SELECT DISTINCT market FROM fills")}
                         | {r["marche"] for r in cx.execute("SELECT DISTINCT marche FROM opportunites WHERE ts >= ?", (depuis,))
                            if r["marche"]})
        ph = ",".join("?" * len(marches)) or "''"
        kv: dict[str, Any] = {}
        for r in cx.execute("SELECT k, v, updated_ms FROM kv"):
            k = r["k"]
            if not (k in KV_AUTORISEES or k in KV_SOUS_CLES or k.startswith(KV_PREFIXES)):
                continue
            try:
                v = json.loads(r["v"])
            except (TypeError, ValueError):
                continue
            if k in KV_SOUS_CLES:
                v = {s: v.get(s) for s in KV_SOUS_CLES[k]} if isinstance(v, dict) else None
            kv[k] = {"v": nettoyer(v), "maj_ms": r["updated_ms"]}
        out: dict[str, Any] = {
            "format": "nelyqor-audit-2", "genere_ms": now, "depuis_ms": depuis, "jours": JOURS,
            "fills": q("fills", "ORDER BY ts, id"),
            "intents": q("intents", "WHERE ts >= ? OR id IN (SELECT intent_id FROM fills) ORDER BY ts", depuis),
            "decisions": q("decisions", "WHERE ts >= ? OR accepted=1 ORDER BY ts", depuis),
            "opportunites": q("opportunites", "WHERE ts >= ? OR origine LIKE 'adaptatif/%' ORDER BY ts", depuis),
            "equity_snapshots": q("equity_snapshots", "ORDER BY ts"),
            "external_flows": q("external_flows", "ORDER BY ts"),
            "predictions": q("predictions", "WHERE ts >= ? ORDER BY ts", depuis),
            "apprentissage": q("apprentissage", "ORDER BY ts"),
            "incidents": q("incidents", "WHERE ts >= ? ORDER BY ts", depuis),
            "external_items": q("external_items", "WHERE available_ms >= ? ORDER BY available_ms", depuis),
            "markets": q("markets"),
            "candles": q("candles", f"WHERE market IN ({ph}) AND ts >= ? ORDER BY market, interval, ts",
                         *marches, depuis - 30 * 86_400_000),
            "kv": kv,
        }
    finally:
        cx.execute("COMMIT")
        cx.close()
    out["resume"] = {k: len(v) for k, v in out.items() if isinstance(v, list)}
    sys.stdout.buffer.write(gzip.compress(json.dumps(out, ensure_ascii=False, separators=(",", ":"), default=str).encode()))
    print(f"export terminé : {json.dumps(out['resume'])}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

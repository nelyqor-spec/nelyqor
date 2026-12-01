#!/usr/bin/env python3
"""PATCH 15 — diagnostic CHIFFRÉ du robot à partir de l'export d'audit (scripts/export_audit.py).

    python3 scripts/analyse_audit.py nelyqor_audit.json.gz [rapport.md]

Reproductible et sans réseau. Distingue les EXÉCUTIONS (ordres remplis) des INVESTISSEMENTS clôturés (positions
regroupées : achats multiples, ventes partielles), puis mesure, position par position, uniquement avec les données
DISPONIBLES au moment de la décision (bougies clôturées avant l'achat) et, a posteriori et séparément, ce qui s'est
passé ensuite (pour juger les sorties). Aucune perte n'est qualifiée d'erreur par principe : chaque catégorie est un
indice mesuré, pas un verdict. Résolution des prix : bougies 1 h enregistrées (les mouvements intra-horaires ne sont
pas visibles : limite indiquée dans le rapport).
"""
from __future__ import annotations

import gzip
import json
import sqlite3
import statistics as st
import sys
import tempfile
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from backend.api import historique as H  # noqa: E402
from backend.storage.db import Database  # noqa: E402

H1 = 3_600_000
RACHAT_MS = 6 * H1


def charger(chemin: str) -> tuple[dict[str, Any], Database]:
    raw = Path(chemin).read_bytes()
    d = json.loads(gzip.decompress(raw) if raw[:2] == b"\x1f\x8b" else raw)
    db = Database(Path(tempfile.mkdtemp()) / "audit.db")
    for t in ("fills", "intents", "decisions", "opportunites", "candles", "equity_snapshots", "apprentissage"):
        rows = [r for r in d.get(t) or [] if "_erreur" not in r]
        if not rows:
            continue
        cols = [c[1] for c in db.q(f"PRAGMA table_info({t})")]  # noqa: S608
        keep = [c for c in rows[0] if c in cols]
        with db.tx() as cx:
            cx.executemany(f"INSERT OR IGNORE INTO {t}({','.join(keep)}) VALUES({','.join('?' * len(keep))})",  # noqa: S608
                           [tuple(r.get(c) for c in keep) for r in rows])
    for k, v in (d.get("kv") or {}).items():
        db.kv_set(k, v["v"], v.get("maj_ms") or 0)
    return d, db


def _bougies(db: Database) -> dict[str, list[tuple[int, float, float, float, float]]]:
    out: dict[str, list[tuple[int, float, float, float, float]]] = defaultdict(list)
    for r in db.q("SELECT market, ts, open, high, low, close FROM candles WHERE interval='1h' ORDER BY market, ts"):
        out[r["market"]].append((int(r["ts"]), float(r["open"]), float(r["high"]), float(r["low"]), float(r["close"])))
    return out


def _fenetre(bs: list[tuple[int, float, float, float, float]], a: int, b: int) -> list[tuple[int, float, float, float, float]]:
    return [x for x in bs if a <= x[0] and x[0] + H1 <= b + H1]


def analyser(d: dict[str, Any], db: Database) -> dict[str, Any]:
    mode = (d.get("kv", {}).get("engine_heartbeat", {}).get("v") or {}).get("mode") or "simulation"
    fills = db.q("SELECT * FROM fills WHERE mode=? ORDER BY ts, id", (mode,))
    pos = H.principal(db, mode)
    vendus = [p for p in pos if p["statut"] == "vendu" and p.get("resultat_net_eur") is not None]
    bs = _bougies(db)
    strat_intent = {r["id"]: r["strategy"] for r in db.q("SELECT id, strategy FROM intents")}
    fill_strat = {f["id"]: strat_intent.get(f["intent_id"]) for f in fills}
    lignes = []
    for p in vendus:
        net, inv = float(p["resultat_net_eur"]), float(p["investi_eur"] or 0)
        frais = float(p["frais_eur"] or 0)
        brut = net + frais
        a0, a1 = int(p["ouverture_ms"] or 0), int(p["cloture_ms"] or 0)
        b = bs.get(p["marche"], [])
        avant = [x for x in b if x[0] + H1 <= a0][-6:]                       # 6 h CLÔTURÉES avant l'achat
        pendant = [x for x in b if a0 <= x[0] + H1 and x[0] <= a1]
        apres = [x for x in b if a1 <= x[0] < a1 + 24 * H1]
        pa, pv = float(p["prix_achat_moyen"] or 0), float(p["prix_vente_moyen"] or 0)
        l: dict[str, Any] = {"id": p["id"], "marche": p["marche"], "net": net, "brut": brut, "frais": frais, "investi": inv,
                             "duree_h": (a1 - a0) / H1 if a0 else None, "achats": p["achats"],
                             "ventes_partielles": p["ventes_partielles"],
                             "strategie": p.get("strategie") or fill_strat.get(p["executions"][0]["id"]) or "inconnue",
                             "raison_vente": "; ".join(p["executions"][-1].get("raisons") or ["non enregistrée"])}
        if avant and pa:
            l["hausse_6h_avant_achat"] = pa / avant[0][1] - 1                   # achat après une forte hausse ?
        if pendant and pa:
            l["gain_max_latent"] = max(x[2] for x in pendant) / pa - 1          # meilleur moment de la position
            l["perte_max_latente"] = min(x[3] for x in pendant) / pa - 1
        if apres and pv:
            l["hausse_max_24h_apres_vente"] = max(x[2] for x in apres) / pv - 1
            l["baisse_max_24h_apres_vente"] = min(x[3] for x in apres) / pv - 1
        lignes.append(l)
    # rachats : nouvel achat du même marché peu après une vente
    rachats = []
    tri = sorted(vendus, key=lambda p: p["cloture_ms"] or 0)
    for p in pos:
        prec = [q for q in tri if q["marche"] == p["marche"] and q["cloture_ms"] and p["ouverture_ms"]
                and 0 <= p["ouverture_ms"] - q["cloture_ms"] <= RACHAT_MS]
        if prec:
            q = prec[-1]
            rachats.append({"marche": p["marche"], "ecart_min": (p["ouverture_ms"] - q["cloture_ms"]) / 60_000,
                            "prix_vente": q["prix_vente_moyen"], "prix_rachat": p["prix_achat_moyen"],
                            "resultat_rachat": p.get("resultat_net_eur"), "statut": p["statut"]})
    # doublons : deux ordres d'achat du même marché à moins de 2 minutes
    achats = [f for f in fills if f["side"] == "buy"]
    doublons = [(a["market"], a["ts"]) for i, a in enumerate(achats)
                for b in achats[i + 1:i + 6] if b["market"] == a["market"] and 0 <= int(b["ts"]) - int(a["ts"]) < 120_000
                and b["intent_id"] != a["intent_id"]]
    nets = [x["net"] for x in lignes]
    gag, per = [x for x in nets if x > 0], [x for x in nets if x < 0]
    par_strat: dict[str, dict[str, Any]] = {}
    for s, xs in _grouper(lignes, "strategie").items():
        n = [x["net"] for x in xs]
        par_strat[s] = {"positions": len(xs), "gagnantes": sum(v > 0 for v in n), "net": round(sum(n), 4),
                        "frais": round(sum(x["frais"] for x in xs), 4), "net_moyen": round(st.fmean(n), 4)}
    eq = db.q("SELECT ts, equity_eur FROM equity_snapshots WHERE mode=? ORDER BY ts", (mode,))
    ad = _adaptatifs(d, db)
    return {
        "mode": mode, "periode": {"premiere_execution_ms": fills[0]["ts"] if fills else None,
                                  "derniere_execution_ms": fills[-1]["ts"] if fills else None},
        "executions": {"total": len(fills), "achats": len(achats), "ventes": len(fills) - len(achats),
                       "frais_eur": round(sum(float(f["fee_eur"] or 0) for f in fills), 4)},
        "positions": {"cloturees": len(vendus), "en_cours": sum(p["statut"] == "en_cours" for p in pos),
                      "non_calculables": sum(p["statut"] == "vendu" for p in pos) - len(vendus),
                      "gagnantes": len(gag), "perdantes": len(per), "neutres": len(nets) - len(gag) - len(per),
                      "taux_reussite": round(len(gag) / len(nets), 4) if nets else None,
                      "net_total": round(sum(nets), 4), "gain_moyen": round(st.fmean(gag), 4) if gag else None,
                      "perte_moyenne": round(st.fmean(per), 4) if per else None,
                      "profit_factor": round(sum(gag) / -sum(per), 3) if per and gag else None,
                      "frais_total": round(sum(x["frais"] for x in lignes), 4),
                      "perdantes_a_cause_des_frais": sum(1 for x in lignes if x["net"] < 0 < x["brut"]),
                      "duree_mediane_h": round(st.median([x["duree_h"] for x in lignes if x["duree_h"] is not None]), 2)
                      if lignes else None},
        "capital": {"debut": float(eq[0]["equity_eur"]) if eq else None, "fin": float(eq[-1]["equity_eur"]) if eq else None},
        "indices": {
            "achats_apres_hausse_6h_sup_3pct": sum(1 for x in lignes if x.get("hausse_6h_avant_achat", 0) > 0.03),
            "jamais_en_gain_net_des_frais": sum(1 for x in lignes if x.get("gain_max_latent", 1) < 0.005),
            "gain_latent_rendu_puis_perte": sum(1 for x in lignes if x["net"] < 0 and x.get("gain_max_latent", 0) > 0.01),
            "vente_puis_hausse_24h_sup_2pct": sum(1 for x in lignes if x.get("hausse_max_24h_apres_vente", 0) > 0.02),
            "perdante_puis_baisse_supplementaire_2pct": sum(1 for x in lignes if x["net"] < 0
                                                           and x.get("baisse_max_24h_apres_vente", 0) < -0.02),
            "rachats_moins_de_6h": len(rachats), "rachats_perdants": sum(1 for r in rachats if float(r["resultat_rachat"] or 0) < 0),
            "achats_doublons_moins_2min": len(doublons)},
        "raisons_de_vente": Counter(x["raison_vente"][:90] for x in lignes).most_common(12),
        "par_strategie": par_strat, "adaptatifs": ad, "positions_detail": lignes, "rachats": rachats,
    }


def _grouper(xs: list[dict[str, Any]], cle: str) -> dict[str, list[dict[str, Any]]]:
    g: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for x in xs:
        g[str(x.get(cle))].append(x)
    return g


def _adaptatifs(d: dict[str, Any], db: Database) -> dict[str, Any]:
    hf = ((d.get("kv", {}).get("haute_frequence") or {}).get("v") or {}).get("adaptatif") or {}
    marches = hf.get("marches") or {}
    statuts = Counter(m.get("statut") for m in marches.values())
    raisons = Counter(r for m in marches.values() for r in (m.get("raisons") or [])[1:2])
    app = db.q("SELECT source, cle, COUNT(*) n, AVG(resultat) moyenne_nette, SUM(resultat > 0) gagnants "
               "FROM apprentissage GROUP BY source, cle ORDER BY n DESC")
    decisions = Counter(o["statut"] for o in d.get("opportunites") or [] if str(o.get("origine", "")).startswith("adaptatif/"))
    return {"marches_suivis": len(marches), "statuts": dict(statuts), "raisons_attente": raisons.most_common(8),
            "decisions_virtuelles": dict(decisions),
            "apprentissage": [dict(r) for r in app[:20]],
            "portefeuilles": {k: {"especes": v.get("especes"), "positions": len(v.get("positions") or {}),
                                  "operations": v.get("operations")} for k, v in (hf.get("portefeuilles") or {}).items()}}


def rapport(a: dict[str, Any]) -> str:
    e, p, i = a["executions"], a["positions"], a["indices"]
    t = ["# Diagnostic chiffré du robot (export d'audit)", "",
         f"Mode : {a['mode']}. Capital (instantanés) : {a['capital']['debut']} € → {a['capital']['fin']} €.", "",
         "## Exécutions et investissements", "",
         f"- Exécutions (ordres remplis) : {e['total']} — {e['achats']} achats, {e['ventes']} ventes ; frais {e['frais_eur']} €.",
         f"- Investissements clôturés : {p['cloturees']} ({p['gagnantes']} gagnants, {p['perdantes']} perdants, "
         f"{p['neutres']} neutres) ; en cours : {p['en_cours']} ; non calculables : {p['non_calculables']}.",
         f"- Taux de réussite par investissement : {p['taux_reussite']} ; net {p['net_total']} € ; gain moyen "
         f"{p['gain_moyen']} € ; perte moyenne {p['perte_moyenne']} € ; profit factor {p['profit_factor']}.",
         f"- Frais des investissements clôturés : {p['frais_total']} € ; perdants qui auraient été gagnants sans frais : "
         f"{p['perdantes_a_cause_des_frais']} ; durée médiane : {p['duree_mediane_h']} h.", "",
         "## Indices (mesurés, pas des verdicts)", ""]
    t += [f"- {k.replace('_', ' ')} : {v}" for k, v in i.items()]
    t += ["", "## Résultats par stratégie", "", "| Stratégie | Positions | Gagnantes | Net € | Frais € | Net moyen € |",
          "|---|---|---|---|---|---|"]
    t += [f"| {s} | {v['positions']} | {v['gagnantes']} | {v['net']} | {v['frais']} | {v['net_moyen']} |"
          for s, v in sorted(a["par_strategie"].items(), key=lambda kv: kv[1]["net"])]
    t += ["", "## Raisons de vente les plus fréquentes", ""] + [f"- {n} × {r}" for r, n in a["raisons_de_vente"]]
    ad = a["adaptatifs"]
    t += ["", "## Portefeuilles adaptatifs", "", f"- Marchés suivis : {ad['marches_suivis']} ; statuts : {ad['statuts']}",
          f"- Décisions virtuelles journalisées : {ad['decisions_virtuelles']}", f"- Raisons d'attente : {ad['raisons_attente']}",
          f"- Portefeuilles : {ad['portefeuilles']}",
          "- Apprentissage (résultat net moyen par configuration, coûts déduits) : "
          + "; ".join(f"{x['cle']} n={x['n']} moy={x['moyenne_nette']:.4f}" for x in ad["apprentissage"][:8]), "",
          "Limite : prix à la résolution des bougies 1 h enregistrées ; les mouvements intra-horaires ne sont pas visibles."]
    return "\n".join(t) + "\n"


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        print(__doc__)
        return 2
    d, db = charger(argv[1])
    a = analyser(d, db)
    txt = rapport(a)
    if len(argv) > 2:
        Path(argv[2]).write_text(txt)
        Path(argv[2]).with_suffix(".json").write_text(json.dumps(a, ensure_ascii=False, indent=1, default=str))
    print(txt)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))

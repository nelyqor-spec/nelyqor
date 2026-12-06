#!/usr/bin/env python3
"""PATCH 15 — diagnostic CHIFFRÉ du robot à partir de l'export d'audit (scripts/export_audit.py).

    python3 scripts/analyse_audit.py nelyqor_audit.json.gz [rapport.md] [--mode simulation] [--depuis MS] [--jusqua MS]

Reproductible et sans réseau. Distingue les EXÉCUTIONS (ordres remplis) des INVESTISSEMENTS clôturés (positions
regroupées, coût moyen courant identique au journal comptable). Toutes les données sont filtrées par MODE et par
PÉRIODE (une position compte dans la période où elle est clôturée).

Principes de mesure (aucune perte n'est qualifiée d'erreur par principe) :
- extrêmes pendant la détention : seulement des bougies ENTIÈREMENT comprises entre l'achat et la vente, à la
  résolution la plus fine disponible (1 min, 5 min, 15 min, puis 1 h) ; couverture insuffisante -> « incertain » ;
- seuils propres à CHAQUE position : ses frais réels (aller-retour), jamais un pourcentage fixe ;
- un mouvement APRÈS la vente n'était pas connu au moment de la décision : il est rapporté comme une observation,
  jamais comme la preuve d'une mauvaise vente ;
- historiques incomplets (vente sans achat enregistré, données manquantes) comptés à part, jamais comme des pertes ;
- performance du capital nette des apports et retraits enregistrés.
"""
from __future__ import annotations

import gzip
import json
import statistics as st
import sys
import tempfile
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from backend.api import historique as H  # noqa: E402
from backend.storage.db import Database  # noqa: E402

MS = {"1m": 60_000, "5m": 300_000, "15m": 900_000, "1h": 3_600_000}
RACHAT_MS = 6 * 3_600_000
COUVERTURE_MIN = 0.5


def charger(chemin: str) -> tuple[dict[str, Any], Database]:
    raw = Path(chemin).read_bytes()
    d = json.loads(gzip.decompress(raw) if raw[:2] == b"\x1f\x8b" else raw)
    db = Database(Path(tempfile.mkdtemp()) / "audit.db")
    for t in ("fills", "intents", "decisions", "opportunites", "candles", "equity_snapshots", "apprentissage",
              "external_flows"):
        rows = [r for r in d.get(t) or [] if "_erreur" not in r]
        if not rows:
            continue
        cols = [c[1] for c in db.q(f"PRAGMA table_info({t})")]  # noqa: S608
        keep = [c for c in rows[0] if c in cols]
        with db.tx() as cx:
            cx.executemany(f"INSERT OR IGNORE INTO {t}({','.join(keep)}) VALUES({','.join('?' * len(keep))})",  # noqa: S608
                           [tuple(json.dumps(r.get(c)) if isinstance(r.get(c), (dict, list)) else r.get(c) for c in keep)
                            for r in rows])
    for k, v in (d.get("kv") or {}).items():
        db.kv_set(k, v["v"], v.get("maj_ms") or 0)
    return d, db


def _series(d: dict[str, Any], db: Database) -> dict[str, dict[str, list[tuple[int, float, float]]]]:
    """marché -> intervalle -> [(début, plus haut, plus bas)] : bougies de la base + bougies fines publiées."""
    out: dict[str, dict[str, list[tuple[int, float, float]]]] = defaultdict(dict)
    for r in db.q("SELECT market, interval, ts, high, low FROM candles ORDER BY market, interval, ts"):
        if r["interval"] in MS:
            out[r["market"]].setdefault(r["interval"], []).append((int(r["ts"]), float(r["high"]), float(r["low"])))
    for k, v in (d.get("kv") or {}).items():
        if k.startswith("graphique_") and isinstance(v.get("v"), dict):
            for iv, bs in (v["v"].get("bougies") or {}).items():
                if iv in MS and bs:
                    deja = {x[0] for x in out[k[10:]].get(iv, [])}
                    out[k[10:]].setdefault(iv, []).extend(
                        (int(x[0]), float(x[2]), float(x[3])) for x in bs if int(x[0]) not in deja)
    for m in out.values():
        for iv in m:
            m[iv].sort()
    return out


def extremes(series: dict[str, list[tuple[int, float, float]]], a: int, b: int) -> dict[str, Any]:
    """Plus haut / plus bas pendant [a, b] avec les seules bougies ENTIÈREMENT incluses, à la résolution la plus fine
    couvrant au moins la moitié de la durée. Sinon : incertain (aucune valeur rapportée)."""
    duree = max(1, b - a)
    for iv in ("1m", "5m", "15m", "1h"):
        bs = [x for x in series.get(iv, []) if x[0] >= a and x[0] + MS[iv] <= b]
        couv = len(bs) * MS[iv] / duree
        if bs and couv >= COUVERTURE_MIN:
            return {"resolution": iv, "couverture": round(min(couv, 1.0), 3), "haut": max(x[1] for x in bs),
                    "bas": min(x[2] for x in bs), "incertain": couv < 0.9}
    return {"resolution": None, "couverture": 0.0, "incertain": True}


def apres(series: dict[str, list[tuple[int, float, float]]], t: int, duree: int) -> dict[str, Any] | None:
    for iv in ("1m", "5m", "15m", "1h"):
        bs = [x for x in series.get(iv, []) if x[0] >= t and x[0] + MS[iv] <= t + duree]
        if bs and len(bs) * MS[iv] >= COUVERTURE_MIN * duree:
            return {"resolution": iv, "haut": max(x[1] for x in bs), "bas": min(x[2] for x in bs)}
    return None


def profit_factor(gains: list[float], pertes: list[float]) -> dict[str, Any]:
    g, p = sum(gains), -sum(pertes)
    if not gains and not pertes:
        return {"valeur": None, "note": "aucune position clôturée"}
    if p == 0:
        return {"valeur": None, "note": "aucune perte : profit factor non défini (infini)"}
    return {"valeur": round(g / p, 3), "note": "aucun gain" if not gains else None}


MOTIFS_DOCUMENTES = {
    "sortie": "sortie au marché (sous-motif non documenté)",
    "recuperation": "sortie de récupération",
    "liquidation": "liquidation",
    "take_profit": "objectif de gain",
}


def motif_intention(fill: Any, intent: Any, motifs: dict[str, Any]) -> tuple[str, str]:
    """La proximité dans le temps d'une décision n'est pas une preuve de rattachement."""
    if (fill is None or intent is None or fill["intent_id"] != intent["id"]
            or fill["mode"] != intent["mode"] or fill["market"] != intent["market"]
            or fill["side"] != "sell" or intent["side"] != "sell"):
        return "non documentée", "intention de vente non confirmée"
    if intent["order_type"] in ("stopLoss", "stopLossLimit"):
        return "ordre stop exécuté", "type de l’intention rattachée au fill"
    code = motifs.get(intent["id"])
    if fill["mode"] == "simulation" and isinstance(code, str) and code in MOTIFS_DOCUMENTES:
        return MOTIFS_DOCUMENTES[code], "code de l’intention rattachée au fill"
    return "non documentée", "intention rattachée sans motif précis"


def analyser(d: dict[str, Any], db: Database, mode: str | None = None, depuis: int | None = None,
             jusqua: int | None = None) -> dict[str, Any]:
    mode = mode or (d.get("kv", {}).get("engine_heartbeat", {}).get("v") or {}).get("mode") or "simulation"
    a_ms, b_ms = depuis or 0, jusqua or 2**62

    def dans(t: Any) -> bool:
        return t is not None and a_ms <= int(t) <= b_ms

    fills = [f for f in db.q("SELECT * FROM fills WHERE mode=? ORDER BY ts, id", (mode,)) if dans(f["ts"])]
    pos = H.principal(db, mode)       # reconstruction complète (coût moyen courant), puis filtre de période
    vendus_tous = [p for p in pos if p["statut"] == "vendu" and dans(p.get("cloture_ms"))]
    vendus = [p for p in vendus_tous if p.get("resultat_net_eur") is not None]
    incomplets = [p for p in vendus_tous if p.get("resultat_net_eur") is None]
    ser = _series(d, db)
    strat_intent = {r["id"]: r["strategy"] for r in db.q("SELECT id, strategy FROM intents")}
    fill_strat = {f["id"]: strat_intent.get(f["intent_id"]) for f in db.q("SELECT id, intent_id FROM fills")}
    ventes_fills = {f["id"]: f for f in fills if f["side"] == "sell"}
    intentions = {r["id"]: r for r in db.q("SELECT id, mode, market, side, order_type FROM intents WHERE mode=?", (mode,))}
    motifs = {r.get("id"): r.get("motif_intention") for r in (d.get("intents") or []) if isinstance(r, dict)}
    lignes = []
    for p in vendus:
        fill_dernier = ventes_fills.get(p["executions"][-1]["id"])
        intention = intentions.get(fill_dernier["intent_id"]) if fill_dernier is not None else None
        raison, preuve = motif_intention(fill_dernier, intention, motifs)
        net, frais = float(p["resultat_net_eur"]), float(p["frais_eur"] or 0)
        cout = float(p["investi_eur"] or 0) + float(p["frais_achat_eur"] or 0)
        seuil = frais / cout if cout else None                  # frais RÉELS aller-retour de CETTE position
        a0, a1 = int(p["ouverture_ms"] or 0), int(p["cloture_ms"] or 0)
        pa, pv = float(p["prix_achat_moyen"] or 0), float(p["prix_vente_moyen"] or 0)
        s = ser.get(p["marche"], {})
        li: dict[str, Any] = {"id": p["id"], "marche": p["marche"], "net": net, "brut": net + frais, "frais": frais,
                              "cout": cout, "seuil_frais": seuil, "duree_h": (a1 - a0) / 3_600_000 if a0 else None,
                              "achats": p["achats"], "ventes_partielles": p["ventes_partielles"],
                              "strategie": p.get("strategie") or fill_strat.get(p["executions"][0]["id"]) or "inconnue",
                              "raison_vente": raison, "preuve_raison_vente": preuve}
        if a0 and pa:
            av = apres(s, a0 - 6 * 3_600_000, 6 * 3_600_000)   # 6 h AVANT l'achat (connues au moment de la décision)
            if av:
                li["hausse_6h_avant_achat"] = pa / av["bas"] - 1
        ex = extremes(s, a0, a1) if a0 and a1 > a0 else {"incertain": True, "resolution": None, "couverture": 0.0}
        li["extremes"] = ex
        if ex.get("haut") is not None and pa:
            li["gain_max_latent"] = ex["haut"] / pa - 1
            li["perte_max_latente"] = ex["bas"] / pa - 1
        ap = apres(s, a1, 24 * 3_600_000) if pv else None
        if ap:
            li["apres_vente_24h"] = {"hausse_max": ap["haut"] / pv - 1, "baisse_max": ap["bas"] / pv - 1,
                                     "resolution": ap["resolution"]}
        lignes.append(li)
    tri = sorted(vendus, key=lambda p: p["cloture_ms"] or 0)
    rachats = []
    for p in pos:
        if not dans(p.get("ouverture_ms")):
            continue
        prec = [q for q in tri if q["marche"] == p["marche"] and p["ouverture_ms"] and q["cloture_ms"]
                and 0 <= p["ouverture_ms"] - q["cloture_ms"] <= RACHAT_MS]
        if prec:
            q = prec[-1]
            rachats.append({"marche": p["marche"], "ecart_min": (p["ouverture_ms"] - q["cloture_ms"]) / 60_000,
                            "meme_strategie": (p.get("strategie") or "") == (q.get("strategie") or ""),
                            "resultat_rachat": p.get("resultat_net_eur"), "statut": p["statut"]})
    achats = [f for f in fills if f["side"] == "buy"]
    doublons = [(x["market"], x["ts"]) for i, x in enumerate(achats)
                for y in achats[i + 1:i + 6] if y["market"] == x["market"] and 0 <= int(y["ts"]) - int(x["ts"]) < 120_000
                and y["intent_id"] != x["intent_id"]]
    nets = [x["net"] for x in lignes]
    gag, per = [x for x in nets if x > 0], [x for x in nets if x < 0]
    par_strat = {s: {"positions": len(xs), "gagnantes": sum(x["net"] > 0 for x in xs), "net": round(sum(x["net"] for x in xs), 4),
                     "frais": round(sum(x["frais"] for x in xs), 4), "net_moyen": round(st.fmean(x["net"] for x in xs), 4),
                     "profit_factor": profit_factor([x["net"] for x in xs if x["net"] > 0],
                                                    [x["net"] for x in xs if x["net"] < 0])["valeur"]}
                 for s, xs in _grouper(lignes, "strategie").items()}
    mesurables = [x for x in lignes if x.get("gain_max_latent") is not None and x["seuil_frais"] is not None]
    apres_v = [x for x in lignes if x.get("apres_vente_24h") and x["seuil_frais"] is not None]
    return {
        "mode": mode, "periode": {"depuis_ms": depuis, "jusqua_ms": jusqua,
                                  "premiere_execution_ms": fills[0]["ts"] if fills else None,
                                  "derniere_execution_ms": fills[-1]["ts"] if fills else None},
        "executions": {"total": len(fills), "achats": len(achats), "ventes": len(fills) - len(achats),
                       "frais_eur": round(sum(float(f["fee_eur"] or 0) for f in fills), 4)},
        "positions": {"cloturees": len(vendus), "historique_incomplet": len(incomplets),
                      "en_cours": sum(p["statut"] == "en_cours" for p in pos),
                      "gagnantes": len(gag), "perdantes": len(per), "neutres": len(nets) - len(gag) - len(per),
                      "taux_reussite": round(len(gag) / len(nets), 4) if nets else None,
                      "net_total": round(sum(nets), 4), "gain_moyen": round(st.fmean(gag), 4) if gag else None,
                      "perte_moyenne": round(st.fmean(per), 4) if per else None,
                      "esperance_par_position": round(st.fmean(nets), 4) if nets else None,
                      "profit_factor": profit_factor(gag, per),
                      "frais_total": round(sum(x["frais"] for x in lignes), 4),
                      "perdantes_a_cause_des_frais": sum(1 for x in lignes if x["net"] < 0 < x["brut"]),
                      "duree_mediane_h": round(st.median([x["duree_h"] for x in lignes if x["duree_h"] is not None]), 2)
                      if lignes else None},
        "capital": _capital(db, mode, a_ms, b_ms),
        "indices": {
            "achats_apres_hausse_6h_sup_3pct": sum(1 for x in lignes if (x.get("hausse_6h_avant_achat") or 0) > 0.03),
            "extremes_mesurables": len(mesurables), "extremes_incertains": len(lignes) - len(mesurables),
            "jamais_au_dessus_des_frais": sum(1 for x in mesurables if x["gain_max_latent"] < x["seuil_frais"]),
            "gain_superieur_a_2x_frais_puis_perte": sum(1 for x in mesurables if x["net"] < 0
                                                        and x["gain_max_latent"] > 2 * x["seuil_frais"]),
            "apres_vente_hausse_sup_2x_frais_24h (observation a posteriori)": sum(
                1 for x in apres_v if x["apres_vente_24h"]["hausse_max"] > 2 * x["seuil_frais"]),
            "apres_vente_perdante_baisse_encore_sup_2x_frais_24h (observation a posteriori)": sum(
                1 for x in apres_v if x["net"] < 0 and x["apres_vente_24h"]["baisse_max"] < -2 * x["seuil_frais"]),
            "rachats_moins_de_6h": len(rachats), "rachats_meme_strategie": sum(r["meme_strategie"] for r in rachats),
            "rachats_perdants": sum(1 for r in rachats if r["resultat_rachat"] is not None and float(r["resultat_rachat"]) < 0),
            "achats_doublons_moins_2min": len(doublons)},
        "raisons_de_vente": Counter(x["raison_vente"][:90] for x in lignes).most_common(12),
        "par_strategie": par_strat, "adaptatifs": _adaptatifs(d, db), "positions_detail": lignes, "rachats": rachats,
    }


def _capital(db: Database, mode: str, a: int, b: int) -> dict[str, Any]:
    eq = [r for r in db.q("SELECT ts, equity_eur FROM equity_snapshots WHERE mode=? ORDER BY ts", (mode,)) if a <= r["ts"] <= b]
    if not eq:
        return {"debut": None, "fin": None, "note": "aucun instantané du capital sur la période"}
    t0, t1 = int(eq[0]["ts"]), int(eq[-1]["ts"])
    flux = db.q("SELECT kind, value_eur FROM external_flows WHERE mode=? AND identified=1 AND ts > ? AND ts <= ?", (mode, t0, t1))
    net = sum(float(f["value_eur"]) * (1 if f["kind"] == "deposit" else -1) for f in flux)
    debut, fin = float(eq[0]["equity_eur"]), float(eq[-1]["equity_eur"])
    return {"debut": debut, "fin": fin, "apports_nets": round(net, 4), "variation_hors_apports": round(fin - debut - net, 4),
            "rendement_hors_apports": round((fin - debut - net) / debut, 6) if debut else None}


def _grouper(xs: list[dict[str, Any]], cle: str) -> dict[str, list[dict[str, Any]]]:
    g: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for x in xs:
        g[str(x.get(cle))].append(x)
    return g


def _adaptatifs(d: dict[str, Any], db: Database) -> dict[str, Any]:
    kv = d.get("kv", {})
    hf = ((kv.get("haute_frequence") or {}).get("v") or {}).get("adaptatif") or \
        ((kv.get("archive_adaptatifs") or {}).get("v") or {}).get("derniere_publication") or {}
    marches = hf.get("marches") or {}
    app = db.q("SELECT source, cle, COUNT(*) n, AVG(resultat) moyenne_nette, SUM(resultat > 0) gagnants "
               "FROM apprentissage WHERE source='adaptatif' GROUP BY source, cle ORDER BY n DESC")
    decisions = Counter(o["statut"] for o in d.get("opportunites") or [] if str(o.get("origine", "")).startswith("adaptatif/"))
    return {"marches_suivis": len(marches), "statuts": dict(Counter(m.get("statut") for m in marches.values())),
            "raisons_attente": Counter(r for m in marches.values() for r in (m.get("raisons") or [])[1:2]).most_common(8),
            "decisions_virtuelles": dict(decisions), "apprentissage": [dict(r) for r in app[:20]],
            "configurations_apprises": len(app),
            "configurations_moyenne_positive": sum(1 for r in app if (r["moyenne_nette"] or 0) > 0),
            "portefeuilles": {k: {"especes": v.get("especes"), "positions": len(v.get("positions") or {}),
                                  "operations": v.get("operations")} for k, v in (hf.get("portefeuilles") or {}).items()}}


def rapport(a: dict[str, Any]) -> str:
    e, p, i, c = a["executions"], a["positions"], a["indices"], a["capital"]
    pf = p["profit_factor"]
    t = ["# Diagnostic chiffré du robot (export d'audit)", "",
         f"Mode : {a['mode']} — période : {a['periode']}.", "",
         f"Capital (instantanés) : {c.get('debut')} € → {c.get('fin')} € ; apports nets {c.get('apports_nets')} € ; "
         f"variation hors apports {c.get('variation_hors_apports')} € ({c.get('rendement_hors_apports')}).", "",
         "## Exécutions et investissements", "",
         f"- Exécutions (ordres remplis) : {e['total']} — {e['achats']} achats, {e['ventes']} ventes ; frais {e['frais_eur']} €.",
         f"- Investissements clôturés et calculables : {p['cloturees']} ({p['gagnantes']} gagnants, {p['perdantes']} perdants, "
         f"{p['neutres']} neutres) ; historiques incomplets (non comptés) : {p['historique_incomplet']} ; en cours : {p['en_cours']}.",
         f"- Taux de réussite par investissement : {p['taux_reussite']} ; net {p['net_total']} € ; espérance par position "
         f"{p['esperance_par_position']} € ; gain moyen {p['gain_moyen']} € ; perte moyenne {p['perte_moyenne']} € ; "
         f"profit factor {pf['valeur']}{(' (' + pf['note'] + ')') if pf.get('note') else ''}.",
         f"- Frais des positions clôturées : {p['frais_total']} € ; perdantes qui auraient été gagnantes sans frais : "
         f"{p['perdantes_a_cause_des_frais']} ; durée médiane : {p['duree_mediane_h']} h.", "",
         "## Indices (mesurés, pas des verdicts)", "",
         "Seuils propres à chaque position (ses frais réels). Extrêmes : bougies entièrement comprises dans la détention ; "
         "les mouvements après une vente n'étaient pas connus au moment de la décision.", ""]
    t += [f"- {k.replace('_', ' ')} : {v}" for k, v in i.items()]
    t += ["", "## Résultats par stratégie", "", "| Stratégie | Positions | Gagnantes | Net € | Frais € | Net moyen € | PF |",
          "|---|---|---|---|---|---|---|"]
    t += [f"| {s} | {v['positions']} | {v['gagnantes']} | {v['net']} | {v['frais']} | {v['net_moyen']} | {v['profit_factor']} |"
          for s, v in sorted(a["par_strategie"].items(), key=lambda kv: kv[1]["net"])]
    t += ["", "## Raisons de vente les plus fréquentes", ""] + [f"- {n} × {r}" for r, n in a["raisons_de_vente"]]
    ad = a["adaptatifs"]
    t += ["", "## Portefeuilles adaptatifs", "", f"- Marchés suivis : {ad['marches_suivis']} ; statuts : {ad['statuts']}",
          f"- Décisions virtuelles journalisées : {ad['decisions_virtuelles']}",
          f"- Configurations apprises : {ad['configurations_apprises']} dont {ad['configurations_moyenne_positive']} à moyenne "
          f"nette positive", f"- Raisons d'attente : {ad['raisons_attente']}", f"- Portefeuilles : {ad['portefeuilles']}",
          "- Apprentissage (résultat net moyen par configuration, coûts déduits) : "
          + "; ".join(f"{x['cle']} n={x['n']} moy={x['moyenne_nette']:.4f}" for x in ad["apprentissage"][:8])]
    return "\n".join(t) + "\n"


def main(argv: list[str]) -> int:
    opt, pos, k = {}, [], 1
    while k < len(argv):
        if argv[k].startswith("--") and k + 1 < len(argv):
            opt[argv[k][2:]] = argv[k + 1]
            k += 2
        else:
            pos.append(argv[k])
            k += 1
    if not pos:
        print(__doc__)
        return 2
    d, db = charger(pos[0])
    a = analyser(d, db, opt.get("mode"), int(opt["depuis"]) if "depuis" in opt else None,
                 int(opt["jusqua"]) if "jusqua" in opt else None)
    txt = rapport(a)
    if len(pos) > 1:
        Path(pos[1]).write_text(txt)
        Path(pos[1]).with_suffix(".json").write_text(json.dumps(a, ensure_ascii=False, indent=1, default=str))
    print(txt)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))

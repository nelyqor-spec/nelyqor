"""PATCH 23 (détection active) — ACTIVITÉ PAR STRATÉGIE et MARQUEURS des exécutions, reconstitués en LECTURE SEULE
depuis le journal réel du moteur (exécutions → intentions → décisions). Aucune estimation : un chiffre absent du
journal est affiché comme absent.

- Une position (cycle) commence au premier achat qui fait passer la quantité détenue de zéro à positive et se termine
  à la vente qui la ramène à zéro. Elle est attribuée à la stratégie de son PREMIER achat (celle qui a décidé
  l'ouverture) ; un renfort décidé par une autre stratégie est compté dans les achats de celle-ci.
- Résultat réalisé = ventes − achats − frais (achat et vente), en euros ; réussite = résultat > 0.
"""
from __future__ import annotations

import json
from decimal import Decimal
from typing import Any

from ..core.num import D

ZERO = D("1e-12")


def _executions(database: Any, mode: str, market: str | None = None) -> list[dict[str, Any]]:
    q = ("SELECT f.id, f.ts, f.market, f.side, f.amount, f.price, f.fee_eur, i.strategy FROM fills f "
         "LEFT JOIN intents i ON i.id = f.intent_id WHERE f.mode=? AND (? IS NULL OR f.market=?) ORDER BY f.ts, f.rowid")
    return [dict(r) for r in database.q(q, (mode, market, market))]


def cycles(database: Any, mode: str, market: str | None = None) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """(cycles, marqueurs). Un cycle encore ouvert porte `cloture_ms = None`."""
    out: list[dict[str, Any]] = []
    marq: list[dict[str, Any]] = []
    cur: dict[str, dict[str, Any]] = {}
    for f in _executions(database, mode, market):
        mk, a, px = f["market"], D(f["amount"]), D(f["price"])
        fee = D(f["fee_eur"] or "0")
        strat = f["strategy"] or "inconnue"
        c = cur.get(mk)
        if c is None:
            if f["side"] != "buy":            # vente sans achat connu (journal partiel) : marqueur seul, sans résultat
                marq.append({"t": int(f["ts"]), "prix": float(px), "sens": "vente", "strategie": strat,
                             "quantite": str(a), "resultat_eur": None, "rendement": None, "nature": "vente"})
                continue
            c = cur[mk] = {"marche": mk, "strategie": strat, "ouverture_ms": int(f["ts"]), "cloture_ms": None,
                           "qte": D(0), "achats_eur": D(0), "ventes_eur": D(0), "frais_eur": D(0), "achats": 0,
                           "ventes": 0, "achats_par_strategie": {}}
        c["frais_eur"] += fee
        m = {"t": int(f["ts"]), "prix": float(px), "strategie": strat, "quantite": str(a)}
        if f["side"] == "buy":
            c["nature_achat"] = "ouverture" if c["qte"] <= ZERO else "renfort"
            c["qte"] += a
            c["achats_eur"] += a * px
            c["achats"] += 1
            c["achats_par_strategie"][strat] = c["achats_par_strategie"].get(strat, 0) + 1
            marq.append({**m, "sens": "achat", "nature": c["nature_achat"], "resultat_eur": None, "rendement": None})
        else:
            c["qte"] -= a
            c["ventes_eur"] += a * px
            c["ventes"] += 1
            complete = c["qte"] <= ZERO
            m.update(sens="vente", nature="vente_complete" if complete else "vente_partielle",
                     strategie=c["strategie"], resultat_eur=None, rendement=None)
            if complete:
                res = c["ventes_eur"] - c["achats_eur"] - c["frais_eur"]
                c["cloture_ms"] = int(f["ts"])
                c["resultat_eur"] = res
                c["rendement"] = (res / c["achats_eur"]) if c["achats_eur"] else None
                m["resultat_eur"] = str(res.quantize(D("0.01")))
                m["rendement"] = float(c["rendement"]) if c["rendement"] is not None else None
                out.append(c)
                cur.pop(mk)
            marq.append(m)
    out.extend(cur.values())
    return out, marq


def _decision(r: Any) -> dict[str, Any]:
    try:
        raisons = json.loads(r["reasons"] or "[]")
    except ValueError:
        raisons = []
    return {"ts": int(r["ts"]), "marche": r["market"], "action": r["action"], "acceptee": bool(r["accepted"]),
            "raisons": raisons[:4] if isinstance(raisons, list) else [str(raisons)]}


def activite(database: Any, mode: str, catalogue: list[dict[str, Any]], marches_suivis: int | None) -> dict[str, Any]:
    """Carte par stratégie. `catalogue` : [{nom, libelle, etat}] (actives puis laboratoire)."""
    cyc, _ = cycles(database, mode)
    noms = [c["nom"] for c in catalogue]
    for c in cyc:                                     # stratégie inconnue du catalogue (ancienne, renommée…)
        if c["strategie"] not in noms:
            catalogue.append({"nom": c["strategie"], "libelle": c["strategie"], "etat": "historique"})
            noms.append(c["strategie"])
    cartes = []
    for s in catalogue:
        nom = s["nom"]
        mes = [c for c in cyc if c["strategie"] == nom]
        clos = [c for c in mes if c["cloture_ms"] is not None]
        res = sum((c["resultat_eur"] for c in clos), Decimal(0))
        achats = sum(c["achats_par_strategie"].get(nom, 0) for c in cyc)
        ventes = sum(c["ventes"] for c in mes)
        der = database.q("SELECT ts, market, action, accepted, reasons FROM decisions WHERE mode=? AND strategy=? "
                         "AND hypothetical=0 ORDER BY ts DESC LIMIT 1", (mode, nom))
        der_achat = database.q("SELECT ts, market, action, accepted, reasons FROM decisions WHERE mode=? AND "
                               "strategy=? AND action='acheter' AND accepted=1 ORDER BY ts DESC LIMIT 1", (mode, nom))
        der_refus = database.q("SELECT ts, market, action, accepted, reasons FROM decisions WHERE mode=? AND "
                               "strategy=? AND action='acheter' AND accepted=0 ORDER BY ts DESC LIMIT 1", (mode, nom))
        der_vente = database.q("SELECT ts, market, action, accepted, reasons FROM decisions WHERE mode=? AND "
                               "strategy=? AND action IN ('vendre','reduire') ORDER BY ts DESC LIMIT 1", (mode, nom))
        cartes.append({
            "nom": nom, "libelle": s.get("libelle") or nom, "etat": s.get("etat"),
            "marches_surveilles": marches_suivis if s.get("etat") == "active" else 0,
            "positions_ouvertes": [c["marche"] for c in mes if c["cloture_ms"] is None],
            "achats": achats, "ventes": ventes, "positions_cloturees": len(clos),
            "resultat_realise_eur": str(res.quantize(D("0.01"))),
            "taux_reussite": (sum(1 for c in clos if c["resultat_eur"] > 0) / len(clos)) if clos else None,
            "dernier_signal": _decision(der[0]) if der else None,
            "dernier_achat": _decision(der_achat[0]) if der_achat else None,
            "dernier_refus": _decision(der_refus[0]) if der_refus else None,
            "derniere_vente": _decision(der_vente[0]) if der_vente else None})
    return {"mode": mode, "strategies": cartes,
            "note": "Reconstitué du journal réel des exécutions (frais inclus) ; une position est attribuée à la "
                    "stratégie de son premier achat. Résultats passés : aucune garantie."}


def apprentissage(database: Any, mode: str, ouvertures: list[dict[str, Any]]) -> dict[str, Any]:
    """Positions CLÔTURÉES, par stratégie × condition de marché (régime enregistré à l'achat), après frais ; meilleures
    et pires positions avec les raisons enregistrées à l'achat. Observation seulement : aucune stratégie active n'est
    modifiée à partir de ces chiffres (toute modification passe par le laboratoire, la validation et l'autorisation)."""
    cyc, _ = cycles(database, mode)
    clos = [c for c in cyc if c["cloture_ms"] is not None]
    ouv = [o for o in ouvertures if isinstance(o, dict) and o.get("mode") == mode]
    lignes: list[dict[str, Any]] = []
    for c in clos:
        cand = [o for o in ouv if o.get("marche") == c["marche"] and abs(int(o.get("ts") or 0) - c["ouverture_ms"])
                <= 30 * 60_000]
        o = min(cand, key=lambda x: abs(int(x.get("ts") or 0) - c["ouverture_ms"])) if cand else {}
        regime = ((o.get("details") or {}).get("regime")) or "non enregistré"
        lignes.append({"marche": c["marche"], "strategie": c["strategie"], "regime": str(regime),
                       "ouverture_ms": c["ouverture_ms"], "cloture_ms": c["cloture_ms"],
                       "resultat_eur": float(c["resultat_eur"]),
                       "rendement": float(c["rendement"]) if c["rendement"] is not None else None,
                       "raisons_achat": list(o.get("raisons") or [])[-3:]})
    groupes: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for x in lignes:
        groupes.setdefault((x["strategie"], x["regime"]), []).append(x)
    table = []
    for (s, r), xs in sorted(groupes.items()):
        rend = [x["rendement"] for x in xs if x["rendement"] is not None]
        table.append({"strategie": s, "regime": r, "positions": len(xs),
                      "resultat_eur": round(sum(x["resultat_eur"] for x in xs), 2),
                      "rendement_moyen": (sum(rend) / len(rend)) if rend else None,
                      "taux_reussite": sum(1 for x in xs if x["resultat_eur"] > 0) / len(xs),
                      "echantillon_suffisant": len(xs) >= 20})
    tri = sorted(lignes, key=lambda x: x["resultat_eur"])
    return {"mode": mode, "positions_cloturees": len(lignes), "par_strategie_et_regime": table,
            "meilleures": tri[::-1][:5], "pires": tri[:5],
            "note": "Résultats RÉALISÉS après frais, par condition de marché enregistrée à l'achat. Moins de 20 positions "
                    "par case : aucune conclusion. Aucune stratégie active n'est modifiée automatiquement ; une piste "
                    "d'amélioration est testée au laboratoire, sur données réelles, avant toute validation."}

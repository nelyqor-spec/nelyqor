"""PATCH 14.1 — historique des investissements des trois portefeuilles indépendants (affichage seulement).

Positions reconstituées UNIQUEMENT depuis les données enregistrées, chaque portefeuille avec SA comptabilité :
- principal : journal des exécutions (`fills`, identifiants uniques), regroupées par position : une position s'ouvre
  au premier achat (quantité nulle avant), cumule les renforts et les ventes partielles, et se clôture à la vente
  qui ramène la quantité à zéro ;
- adaptatifs 500 / 100 : décisions virtuelles journalisées (`opportunites`, origine `adaptatif/<nom>`), complétées
  par le journal exact du portefeuille virtuel et son état courant (positions détenues).

Aucune information manquante n'est inventée : une valeur absente est publiée `None` avec, si utile, une note.

Convention (la même pour les trois portefeuilles) :
  investi = Σ quantité achetée × prix d'achat (hors frais) ; récupéré = Σ quantité vendue × prix de vente (avant frais) ;
  frais = frais d'achat + frais de vente ; résultat net = récupéré − investi − frais (position vendue).
"""
from __future__ import annotations

import json
import re
from decimal import Decimal
from typing import Any

EPS = Decimal("1e-12")
PERIODES_HIST: dict[str, int | None] = {"aujourdhui": -1, "24h": 86_400_000, "7j": 7 * 86_400_000,
                                        "30j": 30 * 86_400_000, "tout": None}
PAGE = 20


def D(x: Any) -> Decimal:
    return Decimal(str(x)) if x not in (None, "") else Decimal(0)


def _s(x: Decimal | None, q: str = "0.0001") -> str | None:
    return None if x is None else str(x.quantize(Decimal(q)))


def _json(x: Any, defaut: Any) -> Any:
    try:
        v = json.loads(x) if isinstance(x, str) else x
        return defaut if v is None else v
    except (TypeError, ValueError):
        return defaut


def _cumuls(p: dict[str, Any]) -> None:
    """Totaux d'une position à partir de ses exécutions (Decimal), au COÛT MOYEN COURANT — exactement la méthode du
    journal comptable (backend/accounting/ledger.py) : chaque vente sort au coût moyen du moment (frais d'achat
    compris) ; un achat ultérieur ne modifie JAMAIS rétroactivement le coût des quantités déjà vendues (PATCH 15).
    Le résultat de chaque vente est inscrit sur l'exécution (`resultat_realise_eur`)."""
    a = [e for e in p["executions"] if e["sens"] == "achat"]
    v = [e for e in p["executions"] if e["sens"] == "vente"]
    qa = sum((D(e["quantite"]) for e in a if e["quantite"] is not None), Decimal(0))
    qv = sum((D(e["quantite"]) for e in v if e["quantite"] is not None), Decimal(0))
    inv = sum((D(e["montant_eur"]) for e in a if e["montant_eur"] is not None), Decimal(0))
    rec = sum((D(e["montant_eur"]) for e in v if e["montant_eur"] is not None), Decimal(0))
    fa = sum((D(e["frais_eur"]) for e in a if e["frais_eur"] is not None), Decimal(0))
    fv = sum((D(e["frais_eur"]) for e in v if e["frais_eur"] is not None), Decimal(0))
    complet = all(e["montant_eur"] is not None and e["frais_eur"] is not None and e["quantite"] is not None
                  for e in p["executions"])
    qte, cout, realise, coherent = Decimal(0), Decimal(0), Decimal(0), True
    if complet:
        for e in p["executions"]:
            fq = D(e.get("frais_quantite_base") or 0)                # commission prélevée en jetons (rare)
            if e["sens"] == "achat":
                qte += D(e["quantite"]) - fq
                cout += D(e["montant_eur"]) + (D(e["frais_eur"]) if not fq else 0)
                continue
            sortant = D(e["quantite"]) + fq
            if qte <= 0 or sortant > qte + EPS:
                coherent = False                                   # vente supérieure à la quantité : jamais complétée
                break
            cout_sortant = cout * sortant / qte
            r = D(e["montant_eur"]) - (D(e["frais_eur"]) if not fq else 0) - cout_sortant
            e["cout_sortant_eur"], e["resultat_realise_eur"] = _s(cout_sortant), _s(r)
            realise += r
            cout -= cout_sortant
            qte -= sortant
    ok = complet and coherent
    p.update({"quantite_achetee": _s(qa, "0.00000001"), "quantite_vendue": _s(qv, "0.00000001"),
              "quantite_restante": _s(max(qa - qv, Decimal(0)), "0.00000001"),
              "investi_eur": _s(inv), "recupere_eur": _s(rec), "frais_achat_eur": _s(fa), "frais_vente_eur": _s(fv),
              "frais_eur": _s(fa + fv), "ventes_partielles": sum(1 for e in v if e["nature"] == "vente_partielle"),
              "achats": len(a), "donnees_completes": ok,
              "cout_restant_eur": _s(cout) if ok else None,
              "prix_achat_moyen": _s(inv / qa, "0.00000001") if qa > 0 else None,
              "prix_vente_moyen": _s(rec / qv, "0.00000001") if qv > 0 else None})
    if not coherent:
        avant = str(p.get("note") or "")
        p["note"] = (avant + " ; " if avant else "") + "vente supérieure à la quantité détenue dans le journal : résultat non calculable"
    if p["statut"] == "vendu":
        res = realise if ok else None
        p["resultat_net_eur"] = _s(res)
        p["rendement"] = _s(res / (inv + fa), "0.000001") if res is not None and inv + fa > 0 else None
        p["duree_ms"] = (p["cloture_ms"] - p["ouverture_ms"]) if p.get("cloture_ms") and p.get("ouverture_ms") else None
    else:
        p["resultat_realise_eur"] = _s(realise) if ok else None
        px = p.get("prix_actuel")
        if px is not None and ok and qte > 0:
            val = qte * D(px)
            lat = val - cout
            p["valeur_actuelle_eur"], p["resultat_latent_eur"] = _s(val), _s(lat)
            p["rendement_latent"] = _s(lat / cout, "0.000001") if cout > 0 else None
        else:
            p["valeur_actuelle_eur"] = p["resultat_latent_eur"] = p["rendement_latent"] = None


# ------------------------------------------------------------------ portefeuille principal (exécutions réelles du moteur)
def _raison_achat(ouvertures: list[dict[str, Any]], decisions: list[Any], mk: str, ts: int) -> tuple[list[str] | None, str | None]:
    o = [x for x in ouvertures if x.get("marche") == mk and 0 <= ts - int(x.get("ts") or 0) <= 15 * 60_000]
    if o:
        return [str(r) for r in (o[-1].get("raisons") or [])] or None, o[-1].get("strategie")
    d = [x for x in decisions if x["market"] == mk and x["action"] == "acheter" and 0 <= ts - int(x["ts"]) <= 15 * 60_000]
    if d:
        return [str(r) for r in _json(d[-1]["reasons"], [])] or None, d[-1]["strategy"]
    return None, None


def _raison_vente(decisions: list[Any], intent: Any, mk: str, ts: int) -> list[str] | None:
    if intent is not None and intent["order_type"] in ("stopLoss", "stopLossLimit"):
        return ["protection déclenchée chez l'échange (ordre stop)"]
    d = [x for x in decisions if x["market"] == mk and x["action"] == "vendre" and 0 <= ts - int(x["ts"]) <= 15 * 60_000]
    return ([str(r) for r in _json(d[-1]["reasons"], [])] or None) if d else None


def principal(db: Any, mode: str) -> list[dict[str, Any]]:
    fills = db.q("SELECT id, intent_id, ts, market, side, amount, price, fee, fee_currency, fee_eur FROM fills "
                 "WHERE mode=? ORDER BY ts, rowid", (mode,))
    intents = {r["id"]: r for r in db.q("SELECT id, order_type, strategy FROM intents WHERE mode=?", (mode,))}
    decisions = db.q("SELECT ts, market, strategy, action, reasons FROM decisions WHERE mode=? AND accepted=1 AND "
                     "hypothetical=0 AND action IN ('acheter','vendre') ORDER BY ts", (mode,))
    ouvertures = [o for o in (db.kv_get("positions_ouvertures", []) or []) if isinstance(o, dict) and o.get("mode") == mode]
    prix = db.kv_get("prix_direct", {}) or {}
    out: list[dict[str, Any]] = []
    cur: dict[str, dict[str, Any]] = {}
    vus: set[str] = set()
    for f in fills:
        if f["id"] in vus:          # jamais de doublon
            continue
        vus.add(f["id"])
        mk, a, px = f["market"], D(f["amount"]), D(f["price"])
        if a <= 0:
            continue
        it = intents.get(f["intent_id"])
        p = cur.get(mk)
        if p is None:
            if f["side"] != "buy":   # vente sans achat enregistré : publiée telle quelle, jamais complétée
                out.append({"id": f"p-{f['id']}", "portefeuille": "principal", "marche": mk, "statut": "vendu",
                            "ouverture_ms": None, "cloture_ms": int(f["ts"]), "strategie": it["strategy"] if it else None,
                            "note": "achat non enregistré dans le journal : résultat non calculable",
                            "executions": [{"id": f["id"], "ts": int(f["ts"]), "sens": "vente", "nature": "vente_complete",
                                            "quantite": str(a), "prix": str(px), "montant_eur": _s(a * px),
                                            "frais_eur": None if f["fee_eur"] in (None, "") else str(D(f["fee_eur"])),
                                            "raisons": _raison_vente(decisions, it, mk, int(f["ts"]))}]})
                out[-1]["executions"][0]["montant_eur"] = None   # rend le résultat explicitement non calculable
                _cumuls(out[-1])
                continue
            r, strat = _raison_achat(ouvertures, decisions, mk, int(f["ts"]))
            p = cur[mk] = {"id": f"p-{f['id']}", "portefeuille": "principal", "marche": mk, "statut": "en_cours",
                           "ouverture_ms": int(f["ts"]), "cloture_ms": None, "qte": Decimal(0), "executions": [],
                           "intent_ouverture": f["intent_id"],
                           "strategie": strat or (it["strategy"] if it else None)}
        avant = p["qte"]
        fq = D(f["fee"]) if f["fee_currency"] == mk.split("-")[0] and f["fee"] else Decimal(0)   # commission en jetons
        p["qte"] = avant + a - fq if f["side"] == "buy" else avant - a - fq
        if f["side"] == "buy":
            nature = "ouverture" if avant <= EPS else "renfort"
            raisons = _raison_achat(ouvertures, decisions, mk, int(f["ts"]))[0]
        else:
            nature = "vente_complete" if p["qte"] <= EPS else "vente_partielle"
            raisons = _raison_vente(decisions, it, mk, int(f["ts"]))
        p["executions"].append({"id": f["id"], "ts": int(f["ts"]), "sens": "achat" if f["side"] == "buy" else "vente",
                                "nature": nature, "quantite": str(a), "prix": str(px), "montant_eur": _s(a * px),
                                "frais_eur": None if f["fee_eur"] in (None, "") else str(D(f["fee_eur"])), "raisons": raisons,
                                "frais_quantite_base": str(D(f["fee"])) if f["fee_currency"] == mk.split("-")[0] and f["fee"] else None})
        if p["qte"] <= EPS:
            p["statut"], p["cloture_ms"] = "vendu", int(f["ts"])
            p.pop("qte")
            _cumuls(p)
            out.append(p)
            cur.pop(mk)
    for mk, p in cur.items():
        p.pop("qte")
        x = prix.get(mk) or {}
        p["prix_actuel"], p["prix_actuel_ms"] = x.get("prix"), x.get("ms")
        _cumuls(p)
        out.append(p)
    _theses(db, mode, out)
    return out


def _theses(db: Any, mode: str, positions: list[dict[str, Any]]) -> None:
    """PATCH 15 : thèse enregistrée avant l'achat, comparée au résultat réel après la clôture."""
    from ..portfolio import these as T

    theses = db.kv_get(f"theses_{mode}", {}) or {}
    if not theses:
        return
    for p in positions:
        t = T.trouver(theses, p["marche"], p.get("ouverture_ms"), p.get("intent_ouverture"))
        if t is None:
            continue
        if p.get("statut") == "vendu":
            r = p.get("rendement")
            duree = (p["cloture_ms"] - p["ouverture_ms"]) if p.get("cloture_ms") and p.get("ouverture_ms") else None
            p["these"] = T.comparer(t, None if r is None else float(r), duree)
        else:
            p["these"] = {"prevision": T.comparer(t, None, None)["prevision"],
                          "note": "position en cours : comparaison après la clôture"}


def bilan_theses(positions: list[dict[str, Any]]) -> dict[str, Any]:
    from ..portfolio import these as T

    return T.bilan([p["these"] for p in positions if p.get("statut") == "vendu" and p.get("these")])


# ------------------------------------------------------------------ portefeuilles adaptatifs (virtuels)
_MONTANT = re.compile(r"montant virtuel ([0-9]+(?:\.[0-9]+)?) €")


def adaptatif(db: Any, nom: str) -> list[dict[str, Any]]:
    """Achat → vente d'une position virtuelle (jamais de vente partielle ni de renfort pour ces portefeuilles)."""
    rows = db.q("SELECT id, ts, marche, statut, raisons, conditions, prix_entree, prix_sortie, quantite, frais_eur, "
                "resultat_eur, execution FROM opportunites WHERE origine=? AND statut IN "
                "('decision_acheter','decision_racheter','decision_vendre') ORDER BY ts, id", (f"adaptatif/{nom}",))
    etat = ((db.kv_get("observateurs_etat") or {}).get("adaptatif") or {}).get("portefeuilles", {}).get(nom) or {}
    journal = {(r.get("marche"), int(r.get("t_vente") or 0)): r for r in etat.get("journal") or []}
    ok = (db.kv_get("archive_adaptatifs_statut") or {}).get("statut") == "reussi"
    arch = (db.kv_get("archive_adaptatifs") or {}) if ok else {}   # PATCH 15 : arrêtés -> dernier état archivé ET vérifié
    src = arch.get("derniere_publication") if arch else (db.kv_get("haute_frequence") or {}).get("adaptatif")
    hf = ((src or {}).get("portefeuilles") or {}).get(nom) or {}
    strat = "Trading adaptatif à court terme — OBSERVATION (portefeuille virtuel, aucun ordre)"
    from ..strategies.adaptative import FRAIS_TAKER as C  # taux de frais de l'observateur (constant)
    c = Decimal(str(C))
    out: list[dict[str, Any]] = []
    ouverts: dict[str, dict[str, Any]] = {}
    vus: set[str] = set()
    for r in rows:
        if r["id"] in vus:
            continue
        vus.add(r["id"])
        mk, ts, ex = r["marche"], int(r["ts"]), _json(r["execution"], {})
        cond = _json(r["conditions"], {})
        if r["statut"] != "decision_vendre":
            m = ex.get("montant")
            note = None
            if m is None:                                   # anciens enregistrements : montant écrit au centime
                g = _MONTANT.search(" ".join(_json(r["raisons"], [])))
                m, note = (g.group(1), "montant d'achat enregistré au centime") if g else (None, None)
            ouverts[mk] = {"ts": ts, "prix": r["prix_entree"], "montant": m, "quantite": ex.get("quantite") or r["quantite"],
                           "raisons": [str(x) for x in _json(r["raisons"], [])] or None, "note": note,
                           "configuration": cond.get("configuration"), "regime": cond.get("regime"),
                           "rachat": r["statut"] == "decision_racheter", "id": r["id"]}
            continue
        b = ouverts.pop(mk, None)
        j = journal.get((mk, ts)) or {}
        notes = []
        # montant payé (frais inclus) : exact s'il est enregistré, sinon résultat / rendement du journal (exact)
        montant = ex.get("montant") if ex.get("montant") is not None else j.get("montant")
        if montant is None and j.get("rendement") not in (None, 0) and j.get("resultat_eur") is not None:
            montant = D(j["resultat_eur"]) / D(j["rendement"])
        if montant is None and b is not None and b.get("montant") is not None:
            montant = b["montant"]
            notes.append(b.get("note") or "montant d'achat de la décision d'achat")
        resultat = ex.get("resultat_eur", j.get("resultat_eur", r["resultat_eur"]))
        p_achat = ex.get("prix_achat") or j.get("entree") or (b or {}).get("prix") or r["prix_entree"]
        p_vente = ex.get("prix_vente") or j.get("sortie")
        t_achat = ex.get("t_achat") or j.get("t_achat") or (b or {}).get("ts")
        qte = ex.get("quantite") or j.get("qte")
        if qte is None and montant is not None and p_achat:
            qte = D(montant) * (1 - c) / D(p_achat)
        execs = []
        if b is None and t_achat is None:
            notes.append("achat non enregistré dans le journal")
        else:
            fa = ex.get("frais_achat") if ex.get("frais_achat") is not None else (D(montant) * c if montant is not None else None)
            execs.append({"id": (b or {}).get("id") or f"{r['id']}-achat", "ts": t_achat, "sens": "achat", "nature": "ouverture",
                          "quantite": None if qte is None else str(qte), "prix": None if p_achat is None else str(p_achat),
                          "montant_eur": _s(D(montant) - D(fa)) if montant is not None and fa is not None else None,
                          "frais_eur": _s(D(fa)) if fa is not None else None, "raisons": (b or {}).get("raisons")})
        if p_vente is None:
            notes.append(f"prix de vente non enregistré (cours acheteur relevé : {r['prix_sortie']})")
        fv = ex.get("frais_vente")
        if fv is None and qte is not None and p_vente is not None:
            fv = D(qte) * D(p_vente) * c
        execs.append({"id": r["id"], "ts": ts, "sens": "vente", "nature": "vente_complete",
                      "quantite": None if qte is None else str(qte), "prix": None if p_vente is None else str(p_vente),
                      "montant_eur": _s(D(qte) * D(p_vente)) if qte is not None and p_vente is not None else None,
                      "frais_eur": _s(D(fv)) if fv is not None else None,
                      "raisons": [str(x) for x in _json(r["raisons"], [])] or None})
        p = {"id": f"a{nom}-{r['id']}", "portefeuille": nom, "marche": mk, "statut": "vendu", "ouverture_ms": t_achat,
             "cloture_ms": ts, "strategie": strat, "executions": execs,
             "configuration": ex.get("configuration") or j.get("configuration") or (b or {}).get("configuration"),
             "regime": ex.get("regime") or j.get("regime") or (b or {}).get("regime"),
             "resultat_enregistre_eur": None if resultat is None else str(resultat)}
        _cumuls(p)
        if resultat is not None and p.get("resultat_net_eur") is not None and abs(D(p["resultat_net_eur"]) - D(resultat)) > Decimal("0.001"):
            notes.append("écart entre le détail recalculé et le résultat enregistré : le résultat enregistré fait foi")
            p["resultat_net_eur"] = _s(D(resultat))
        if p.get("resultat_net_eur") is None and resultat is not None:
            p["resultat_net_eur"] = _s(D(resultat))
            if montant is not None and D(montant) > 0:
                p["rendement"] = _s(D(resultat) / (D(montant) * (1 - c)), "0.000001")
        if notes:
            p["note"] = " ; ".join(notes)
        out.append(p)
    # positions détenues : l'état COURANT du portefeuille virtuel fait foi (quantité et montant exacts)
    for mk, q in (hf.get("positions") or {}).items():
        b = ouverts.get(mk) or {}
        montant, qte = q.get("montant"), q.get("qte")
        fa = D(montant) * c if montant is not None else None
        p = {"id": f"a{nom}-{b.get('id') or mk + '-' + str(q.get('t'))}", "portefeuille": nom, "marche": mk, "statut": "en_cours",
             "ouverture_ms": q.get("t") or b.get("ts"), "cloture_ms": None, "strategie": strat,
             "configuration": q.get("configuration"), "regime": q.get("regime"), "prix_actuel": q.get("prix"),
             "prix_actuel_ms": hf.get("valeur_ts"),
             "executions": [{"id": b.get("id") or f"{mk}-achat", "ts": q.get("t") or b.get("ts"), "sens": "achat", "nature": "ouverture",
                             "quantite": None if qte is None else str(qte), "prix": None if q.get("entree") is None else str(q["entree"]),
                             "montant_eur": _s(D(montant) - fa) if fa is not None else None,
                             "frais_eur": _s(fa) if fa is not None else None, "raisons": b.get("raisons")}]}
        if arch:
            p["note"] = "position virtuelle figée à l'arrêt du portefeuille (PATCH 15) : jamais vendue ni transférée"
        _cumuls(p)
        out.append(p)
    return out


# ------------------------------------------------------------------ filtres, bilan, pagination
def debut_periode(periode: str, now: int) -> int | None:
    d = PERIODES_HIST[periode]
    if d is None:
        return None
    if d == -1:   # « aujourd'hui » : depuis minuit, heure de Paris
        from datetime import datetime
        from zoneinfo import ZoneInfo
        z = ZoneInfo("Europe/Paris")
        return int(datetime.fromtimestamp(now / 1000, z).replace(hour=0, minute=0, second=0, microsecond=0).timestamp() * 1000)
    return now - d


def filtrer(positions: list[dict[str, Any]], onglet: str, debut: int | None) -> list[dict[str, Any]]:
    statut = "vendu" if onglet == "vendus" else "en_cours"
    cle = "cloture_ms" if statut == "vendu" else "ouverture_ms"
    xs = [p for p in positions if p["statut"] == statut and (debut is None or (p.get(cle) or 0) >= debut)]
    return sorted(xs, key=lambda p: (p.get(cle) or 0, p["id"]), reverse=True)


def bilan(vendus: list[dict[str, Any]]) -> dict[str, Any]:
    res = [D(p["resultat_net_eur"]) for p in vendus if p.get("resultat_net_eur") is not None]
    gag, per = sum(1 for x in res if x > 0), sum(1 for x in res if x < 0)
    return {"clotures": len(vendus), "gagnantes": gag, "perdantes": per, "neutres": len(res) - gag - per,
            "non_calculables": len(vendus) - len(res),
            "taux_reussite": _s(Decimal(gag) / Decimal(len(res)), "0.0001") if res else None,
            "benefice_net_eur": _s(sum(res, Decimal(0)), "0.01"),
            "frais_eur": _s(sum((D(p["frais_eur"]) for p in vendus if p.get("frais_eur") is not None), Decimal(0)), "0.01")}


def resume(p: dict[str, Any]) -> dict[str, Any]:
    """Ligne de liste (léger) : sans le détail des exécutions."""
    return {k: v for k, v in p.items() if k != "executions"}

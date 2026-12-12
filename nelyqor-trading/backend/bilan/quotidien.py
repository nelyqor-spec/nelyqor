"""PATCH 30 — BILAN QUOTIDIEN de Nelyqor Trading (journée Europe/Paris), calculé UNIQUEMENT depuis le journal du moteur.

Sources (base du moteur, lecture seule) : ``fills`` (exécutions, dédoublonnées par identifiant : jamais comptées deux
fois, fills partiels compris), ``intents`` (stratégie, type d'ordre), ``decisions`` (signaux acceptés / refusés),
``equity_snapshots`` (capital valorisé, une mesure par minute), ``external_flows`` (apports de capital fictif),
``incidents``, et les clés ``positions_ouvertures`` (raison de l'achat, objectif), ``suivis_securisation_<mode>``
(plus haut, baisse maximale, évolution de la protection, PATCH 30) et ``nouveau_depart`` (réinitialisations).

Règles :
- performance du jour = capital de fin − capital de début − apports nets du jour (un apport n'est pas un gain) ;
- réalisé = cycles (achat → vente, FIFO, frais d'achat ET de vente inclus) dont la VENTE a lieu dans la journée ;
- latent = valeur des positions ouvertes − leur coût (frais d'achat inclus) ; la variation de valeur des positions
  ouvertes est séparée du réalisé ; l'écart de rapprochement éventuel est publié, jamais masqué ;
- une réinitialisation (nouveau départ) pendant la journée est signalée et la performance n'est pas calculée à
  travers elle ;
- toute mesure impossible est publiée ``None`` avec sa raison (« non mesurable »), jamais estimée.
"""
from __future__ import annotations

import json
from collections import defaultdict
from datetime import date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

PARIS = ZoneInfo("Europe/Paris")
VERSION = 1
ND = "non mesurable"


# ------------------------------------------------------------------ journée Europe/Paris
def bornes_jour(jour: str) -> tuple[int, int]:
    """[début, fin[ en ms UTC de la journée civile de Paris (23 h ou 25 h les jours de changement d'heure)."""
    d = date.fromisoformat(jour)
    a = datetime.combine(d, time(0), PARIS)
    b = datetime.combine(d + timedelta(days=1), time(0), PARIS)
    return int(a.timestamp() * 1000), int(b.timestamp() * 1000)


def jour_de(ts_ms: int) -> str:
    return datetime.fromtimestamp(ts_ms / 1000, PARIS).date().isoformat()


def heure_paris(ts_ms: int | None) -> str | None:
    if not ts_ms:
        return None
    return datetime.fromtimestamp(ts_ms / 1000, PARIS).strftime("%H:%M")


def _f(x: Any) -> float:
    try:
        return float(x) if x not in (None, "") else 0.0
    except (TypeError, ValueError):
        return 0.0


def _r(x: float | None, n: int = 2) -> float | None:
    return None if x is None else round(x, n)


# ------------------------------------------------------------------ cycles (positions) depuis les exécutions
def cycles(db: Any, mode: str, jusqu_a: int | None = None) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    """Reconstitue les CYCLES de position (de la première exécution d'achat à une quantité nulle) depuis les fills.
    Renvoie (cycles clôturés, positions ouvertes). Frais en euros (``fee_eur``) comptés une seule fois."""
    # requête fixe (aucune concaténation) : borne haute « infinie » quand aucune n'est donnée
    rows = db.q("SELECT f.id, f.ts, f.market, f.side, f.amount, f.price, f.fee_eur, f.intent_id, i.strategy, "
                "i.order_type, i.details FROM fills f LEFT JOIN intents i ON i.id = f.intent_id "
                "WHERE f.mode=? AND f.ts < ? ORDER BY f.ts, f.rowid",
                (mode, jusqu_a if jusqu_a is not None else 2**62))
    ouverts: dict[str, dict[str, Any]] = {}
    clos: list[dict[str, Any]] = []
    vus: set[str] = set()
    for r in rows:
        if r["id"] in vus:                         # garde : un fill n'est compté qu'une fois
            continue
        vus.add(r["id"])
        q, px, fee = _f(r["amount"]), _f(r["price"]), _f(r["fee_eur"])
        if q <= 0 or px <= 0:
            continue
        mk = r["market"]
        c = ouverts.get(mk)
        if r["side"] == "buy":
            if c is None:
                c = ouverts[mk] = {"marche": mk, "strategie": r["strategy"] or "inconnue", "t_achat": int(r["ts"]),
                                   "intent_achat": r["intent_id"], "qte": 0.0, "cout": 0.0, "investi": 0.0,
                                   "qte_achetee": 0.0, "qte_vendue": 0.0, "recu": 0.0, "frais": 0.0,
                                   "frais_achat": 0.0, "frais_vente": 0.0, "achats": 0, "ventes": 0,
                                   "fills": 0, "intents_vente": [], "types_vente": []}
            c["qte"] += q
            c["qte_achetee"] += q
            c["cout"] += q * px + fee
            c["investi"] += q * px + fee
            c["frais"] += fee
            c["frais_achat"] += fee
            c["achats"] += 1
            c["fills"] += 1
            continue
        if c is None or c["qte"] <= 0:
            continue                                # vente sans achat connu (ex. avant un nouveau départ) : ignorée
        take = min(q, c["qte"])
        part = take / c["qte"]
        cout_sortant = c["cout"] * part
        c["cout"] -= cout_sortant
        c["qte"] -= take
        c["recu"] += take * px - fee * (take / q)
        c["frais"] += fee * (take / q)
        c["frais_vente"] += fee * (take / q)
        c["qte_vendue"] += take
        c["ventes"] += 1
        c["fills"] += 1
        c["t_vente"] = int(r["ts"])
        c["prix_vente_dernier"] = px
        if r["intent_id"] and r["intent_id"] not in c["intents_vente"]:
            c["intents_vente"].append(r["intent_id"])
            c["types_vente"].append(r["order_type"] or "")
        if c["qte"] <= c["qte_achetee"] * 1e-6:   # reliquat d'arrondi négligeable : cycle clos
            c["resultat_net_eur"] = c["recu"] - c["investi"]
            c["rendement_net"] = c["resultat_net_eur"] / c["investi"] if c["investi"] > 0 else None
            c["prix_achat_moyen"] = (c["investi"] - c["frais_achat"]) / c["qte_achetee"]
            c["prix_vente_moyen"] = (c["recu"] + c["frais_vente"]) / c["qte_vendue"] if c["qte_vendue"] else None
            c["duree_min"] = (c["t_vente"] - c["t_achat"]) / 60_000
            clos.append(c)
            del ouverts[mk]
    return clos, ouverts


def _equity_avant(db: Any, mode: str, t: int, tolerance_ms: int = 6 * 3_600_000) -> tuple[float | None, int | None]:
    r = db.one("SELECT ts, equity_eur FROM equity_snapshots WHERE mode=? AND ts<=? ORDER BY ts DESC LIMIT 1", (mode, t))
    if r is None or t - int(r["ts"]) > tolerance_ms:
        return None, None
    return _f(r["equity_eur"]), int(r["ts"])


def _drawdown(vals: list[float]) -> float | None:
    if len(vals) < 2:
        return None
    pic, dd = vals[0], 0.0
    for v in vals:
        pic = max(pic, v)
        dd = max(dd, pic - v)
    return dd


def _depart(db: Any) -> dict[str, Any]:
    v = db.kv_get("nouveau_depart") or {}
    out: dict[str, Any] = {"capital_eur": None, "ts_ms": None}
    if isinstance(v, dict):
        out["capital_eur"] = _f(v.get("capital_eur")) or None
        ts = v.get("ts_ms") or v.get("ts")
        if not ts and v.get("date_utc"):
            try:
                ts = int(datetime.fromisoformat(str(v["date_utc"]).replace("Z", "+00:00")).timestamp() * 1000)
            except ValueError:
                ts = None
        out["ts_ms"] = int(ts) if ts else None
    return out


# ------------------------------------------------------------------ calcul
def calculer(db: Any, mode: str, jour: str, now_ms: int, *, equity_actuelle: float | None = None,
             prix: dict[str, float] | None = None, capital_defaut: float = 100.0) -> dict[str, Any]:
    """Bilan de la journée ``jour`` (AAAA-MM-JJ, Europe/Paris). Provisoire tant que la journée n'est pas close."""
    debut, fin = bornes_jour(jour)
    final = now_ms >= fin
    t_fin = fin if final else now_ms
    dep = _depart(db)
    reset_jour = dep["ts_ms"] is not None and debut <= dep["ts_ms"] < t_fin

    # 1) capital
    cap_debut, ts_debut = _equity_avant(db, mode, debut)
    if reset_jour:
        cap_debut, ts_debut = dep["capital_eur"], dep["ts_ms"]
    if final:
        cap_fin, ts_fin = _equity_avant(db, mode, fin - 1)
    else:
        cap_fin, ts_fin = (equity_actuelle, now_ms) if equity_actuelle is not None else _equity_avant(db, mode, now_ms)
    flux = db.q("SELECT ts, kind, value_eur FROM external_flows WHERE mode=? AND ts>=? AND ts<?",
                (mode, ts_debut or debut, t_fin))
    apports = sum((_f(x["value_eur"]) if x["kind"] == "deposit" else -_f(x["value_eur"])) for x in flux)
    perf_eur = (cap_fin - cap_debut - apports) if cap_fin is not None and cap_debut is not None else None
    perf_pct = perf_eur / cap_debut if perf_eur is not None and cap_debut else None
    base_cumul = dep["capital_eur"] or capital_defaut
    flux_cumul = db.q("SELECT kind, value_eur FROM external_flows WHERE mode=? AND ts>=? AND ts<?",
                      (mode, dep["ts_ms"] or 0, t_fin))
    apports_cumul = sum((_f(x["value_eur"]) if x["kind"] == "deposit" else -_f(x["value_eur"])) for x in flux_cumul)
    cumul_eur = cap_fin - base_cumul - apports_cumul if cap_fin is not None else None

    eq = [_f(r["equity_eur"]) for r in db.q("SELECT equity_eur FROM equity_snapshots WHERE mode=? AND ts>=? AND ts<? "
                                              "ORDER BY ts", (mode, max(debut, dep["ts_ms"] or 0), t_fin))]
    if cap_fin is not None and not final:
        eq.append(cap_fin)
    dd = _drawdown(eq)
    courbe = [[int(r["ts"]), _f(r["equity_eur"])] for r in db.q(
        "SELECT ts, equity_eur FROM equity_snapshots WHERE mode=? AND ts>=? AND ts<? ORDER BY ts",
        (mode, debut, t_fin))]
    if len(courbe) > 300:                                   # courbe allégée pour l'affichage (points réels conservés)
        pas = len(courbe) / 300
        courbe = [courbe[int(i * pas)] for i in range(300)] + [courbe[-1]]

    # 2) cycles : réalisé (ventes du jour) et positions ouvertes (début / fin)
    clos_tous, ouverts_fin = cycles(db, mode, jusqu_a=t_fin)
    _, ouverts_debut = cycles(db, mode, jusqu_a=debut)
    clos = [c for c in clos_tous if debut <= c["t_vente"] < t_fin]
    gains = sum(c["resultat_net_eur"] for c in clos if c["resultat_net_eur"] > 0)
    pertes = sum(c["resultat_net_eur"] for c in clos if c["resultat_net_eur"] <= 0)
    realise = gains + pertes
    frais_jour = sum(_f(r["fee_eur"]) for r in db.q("SELECT DISTINCT id, fee_eur FROM fills WHERE mode=? AND ts>=? AND ts<?",
                                                     (mode, debut, t_fin)))
    px = prix or {}
    latent_fin = None
    if final:
        snap = db.one("SELECT positions_eur FROM equity_snapshots WHERE mode=? AND ts<? ORDER BY ts DESC LIMIT 1",
                      (mode, fin))
        if snap is not None and ts_fin is not None:
            latent_fin = _f(snap["positions_eur"]) - sum(c["cout"] for c in ouverts_fin.values())
    elif all(mk in px for mk in ouverts_fin):
        latent_fin = sum(c["qte"] * px[mk] - c["cout"] for mk, c in ouverts_fin.items())
    snap_d = db.one("SELECT positions_eur, ts FROM equity_snapshots WHERE mode=? AND ts<=? ORDER BY ts DESC LIMIT 1",
                    (mode, debut))
    latent_debut = (_f(snap_d["positions_eur"]) - sum(c["cout"] for c in ouverts_debut.values())
                    if snap_d is not None and debut - int(snap_d["ts"]) <= 6 * 3_600_000 and not reset_jour else
                    (0.0 if reset_jour else None))
    var_latent = latent_fin - latent_debut if latent_fin is not None and latent_debut is not None else None
    ecart = (perf_eur - realise - var_latent) if perf_eur is not None and var_latent is not None else None

    # 3) activité
    dec = db.q("SELECT ts, market, strategy, action, accepted, hypothetical, reasons, details FROM decisions WHERE mode=? "
               "AND ts>=? AND ts<?", (mode, debut, t_fin))
    signaux = [d for d in dec if d["action"] == "acheter" and not d["hypothetical"]]
    acceptes = [d for d in signaux if d["accepted"]]
    achats = db.q("SELECT COUNT(DISTINCT intent_id) n FROM fills WHERE mode=? AND side='buy' AND ts>=? AND ts<?",
                  (mode, debut, t_fin))[0]["n"]
    ventes = db.q("SELECT COUNT(DISTINCT intent_id) n FROM fills WHERE mode=? AND side='sell' AND ts>=? AND ts<?",
                  (mode, debut, t_fin))[0]["n"]
    gagnantes = [c for c in clos if c["resultat_net_eur"] > 0]
    delais = []
    for d in acceptes:
        try:
            iid = json.loads(d["details"] or "{}").get("intent_id")
        except ValueError:
            iid = None
        if iid:
            f = db.one("SELECT MIN(ts) t FROM fills WHERE intent_id=?", (iid,))
            if f is not None and f["t"] is not None:
                delais.append((int(f["t"]) - int(d["ts"])) / 1000)
    analyses = db.kv_get(f"analyses_quotidiennes_{mode}") or {}
    strategies: dict[str, dict[str, Any]] = defaultdict(lambda: {"operations": 0, "resultat_net_eur": 0.0, "gagnantes": 0})
    for c in clos:
        s = strategies[c["strategie"]]
        s["operations"] += 1
        s["resultat_net_eur"] = round(s["resultat_net_eur"] + c["resultat_net_eur"], 4)
        s["gagnantes"] += int(c["resultat_net_eur"] > 0)

    # 4) opérations détaillées
    ouvertures: dict[str, Any] = {str(o.get("intent_id")): o for o in (db.kv_get("positions_ouvertures") or [])
                  if isinstance(o, dict) and o.get("mode") == mode and o.get("intent_id")}
    suivis: dict[str, Any] = {str(s.get("intent_achat")) or f"{s.get('marche')}|{s.get('entry_ts')}": s
              for s in (db.kv_get(f"suivis_securisation_{mode}") or []) if isinstance(s, dict)}
    meta = db.kv_get(f"position_meta_{mode}") or {}
    raisons_vente = _raisons_ventes(db, mode, debut, t_fin)
    ops = [_operation(c, ouvertures, suivis, meta, raisons_vente, px, cloture=True) for c in clos]
    ops += [_operation(c, ouvertures, suivis, meta, raisons_vente, px, cloture=False)
            for c in ouverts_fin.values() if c["t_achat"] >= debut]
    ops.sort(key=lambda o: o["heure_achat_ms"] or 0)

    incidents = db.q("SELECT ts, severity, kind, message FROM incidents WHERE ts>=? AND ts<? ORDER BY ts", (debut, t_fin))
    b: dict[str, Any] = {
        "version": VERSION, "jour": jour, "mode": mode, "statut": "final" if final else "provisoire",
        "fuseau": "Europe/Paris", "debut_ms": debut, "fin_ms": fin, "genere_ms": now_ms, "capital": "FICTIF (simulation)",
        "finances": {
            "capital_debut_eur": _r(cap_debut), "capital_debut_ms": ts_debut,
            "capital_fin_eur": _r(cap_fin), "capital_fin_ms": ts_fin,
            "apports_nets_eur": _r(apports), "performance_eur": _r(perf_eur),
            "performance_pct": _r(perf_pct, 6), "performance_cumulee_eur": _r(cumul_eur),
            "performance_cumulee_pct": _r(cumul_eur / base_cumul, 6) if cumul_eur is not None and base_cumul else None,
            "depuis_ms": dep["ts_ms"], "capital_depart_eur": _r(base_cumul),
            "benefices_realises_eur": _r(gains), "pertes_realisees_eur": _r(pertes), "resultat_realise_eur": _r(realise),
            "latent_fin_eur": _r(latent_fin), "latent_debut_eur": _r(latent_debut),
            "variation_latent_eur": _r(var_latent), "ecart_rapprochement_eur": _r(ecart),
            "frais_eur": _r(frais_jour, 4), "resultat_net_apres_frais_eur": _r(realise),
            "drawdown_jour_eur": _r(dd),
            "drawdown_jour_pct": _r(dd / max(eq), 6) if eq and dd is not None and max(eq) else None,
            "positions_ouvertes": len(ouverts_fin), "reinitialisation": {"pendant_la_journee": reset_jour,
                                                                         "ts_ms": dep["ts_ms"]},
            "notes": _notes(cap_debut, cap_fin, ecart, reset_jour),
        },
        "activite": {
            "cryptos_analysees": analyses.get(jour, {}).get("marches") if isinstance(analyses, dict) else None,
            "cryptos_avec_signal": len({d["market"] for d in signaux}),
            "signaux_detectes": len(signaux), "signaux_acceptes": len(acceptes),
            "signaux_refuses": len(signaux) - len(acceptes), "achats": achats, "ventes": ventes,
            "clotures_gagnantes": len(gagnantes), "clotures_perdantes": len(clos) - len(gagnantes),
            "taux_reussite": _r(len(gagnantes) / len(clos), 4) if clos else None,
            "strategies": dict(strategies),
            "duree_moyenne_min": _r(sum(c["duree_min"] for c in clos) / len(clos), 1) if clos else None,
            "delai_moyen_detection_achat_s": _r(sum(delais) / len(delais), 1) if delais else None,
            "refus_principaux": _refus(signaux),
        },
        "operations": ops,
        "incidents": [{"heure": heure_paris(int(i["ts"])), "gravite": i["severity"], "type": i["kind"],
                       "message": str(i["message"])[:200]} for i in incidents][-20:],
        "courbe_capital": courbe,
    }
    b["analyse"] = analyser(b)
    return b


def _notes(cap_debut: Any, cap_fin: Any, ecart: Any, reset: bool) -> list[str]:
    n = []
    if cap_debut is None:
        n.append("capital de début de journée non mesurable : aucune mesure du capital dans les 6 h précédant minuit")
    if cap_fin is None:
        n.append("capital de fin non mesurable : aucune mesure récente du capital")
    if reset:
        n.append("réinitialisation du portefeuille pendant la journée : la performance part du nouveau départ, "
                 "l'ancien capital n'est pas compté comme une perte")
    if ecart is not None and abs(ecart) >= 0.05:
        n.append(f"écart de rapprochement de {ecart:.2f} € entre la variation du capital et réalisé + latent "
                 "(prix de valorisation différents, poussières, fills hors journée) : publié tel quel")
    return n


def _refus(signaux: list[Any]) -> list[dict[str, Any]]:
    compte: dict[str, int] = defaultdict(int)
    for d in signaux:
        if d["accepted"]:
            continue
        try:
            r = json.loads(d["reasons"] or "[]")
        except ValueError:
            r = []
        motif = str(r[-1] if r else "motif non enregistré")[:90]
        compte[motif] += 1
    return [{"motif": k, "nombre": v} for k, v in sorted(compte.items(), key=lambda x: -x[1])[:6]]


def _raisons_ventes(db: Any, mode: str, debut: int, fin: int) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for d in db.q("SELECT details, reasons FROM decisions WHERE mode=? AND action='vendre' AND accepted=1 AND ts>=? "
                  "AND ts<?", (mode, debut - 86_400_000, fin + 3_600_000)):
        try:
            iid = json.loads(d["details"] or "{}").get("intent_id")
            r = json.loads(d["reasons"] or "[]")
        except ValueError:
            continue
        if iid:
            out[iid] = [str(x) for x in r][:3]
    return out


def _operation(c: dict[str, Any], ouvertures: dict[str, Any], suivis: dict[str, Any], meta: dict[str, Any],
               raisons_vente: dict[str, list[str]], px: dict[str, float], cloture: bool) -> dict[str, Any]:
    o = ouvertures.get(c["intent_achat"]) or {}
    det = o.get("details") or {}
    obj = (det.get("objectifs") or {}) if isinstance(det, dict) else {}
    s = suivis.get(c["intent_achat"]) or (meta.get(c["marche"], {}) or {}).get("securisation") if not cloture else \
        suivis.get(c["intent_achat"])
    motif = None
    if cloture:
        for iid, typ in zip(c["intents_vente"], c["types_vente"], strict=False):
            if iid in raisons_vente:
                motif = "; ".join(raisons_vente[iid])
            elif typ.startswith("stopLoss"):
                motif = ("stop déclenché chez l'échange (seuil de sécurisation des gains)"
                         if s and s.get("seuil") else "stop déclenché chez l'échange (stop de protection)")
        motif = motif or "motif non enregistré (vente antérieure au journal des motifs)"
    prix_achat = c.get("prix_achat_moyen") or ((c["investi"] - c["frais_achat"]) / c["qte_achetee"]
                                               if c["qte_achetee"] else None)
    gain_max = s.get("gain_max_net") if s else None
    rendement = c.get("rendement_net")
    abandonne = (gain_max - rendement) if gain_max is not None and rendement is not None else None
    return {
        "marche": c["marche"], "strategie": c["strategie"], "cloturee": cloture,
        "heure_detection_ms": o.get("ts"), "heure_achat_ms": c["t_achat"],
        "prix_achat": _r(prix_achat, 10) if prix_achat else None, "montant_investi_eur": _r(c["investi"]),
        "raison_achat": list(o.get("raisons") or [])[-3:] or None,
        "objectif_initial_net": obj.get("favorable"), "objectif_initial_prix": obj.get("prix_favorable"),
        "hausse_max_brute": s.get("gain_max_brut") if s else None, "gain_max_net": gain_max,
        "baisse_max": s.get("baisse_max") if s else None,
        "protection": (s.get("historique") or [])[-12:] if s else [],
        "heure_vente_ms": c.get("t_vente") if cloture else None,
        "prix_vente": _r(c.get("prix_vente_moyen"), 10) if cloture else None,
        "motif_vente": motif, "frais_eur": _r(c["frais"], 4),
        "resultat_net_eur": _r(c.get("resultat_net_eur")) if cloture else None,
        "rendement_net": _r(rendement, 6) if cloture else None,
        "abandonne_depuis_sommet": _r(abandonne, 6) if cloture else None,
        "abandonne_eur": _r(abandonne * c["investi"], 2) if cloture and abandonne is not None else None,
        "duree_min": _r(c.get("duree_min"), 1) if cloture else None,
        "valeur_actuelle_eur": _r(c["qte"] * px[c["marche"]]) if not cloture and c["marche"] in px else None,
        "suivi_enregistre": bool(s),
    }


# ------------------------------------------------------------------ analyse des décisions (PATCH 30, § 6)
def _e(x: float, signe: bool = True) -> str:
    """Montant au format français (« +3,74 € », « −1,76 € »)."""
    s = f"{abs(x):,.2f}".replace(",", " ").replace(".", ",") + " €"
    return (("+" if x > 0 else "−" if x < 0 else "") if signe else ("−" if x < 0 else "")) + s


def _p(x: float) -> str:
    return ("+" if x > 0 else "−" if x < 0 else "") + f"{abs(x) * 100:.2f}".replace(".", ",") + " %"


def analyser(b: dict[str, Any]) -> dict[str, Any]:
    """Bonnes et mauvaises décisions de la journée, à partir des SEULES opérations enregistrées. Trois niveaux séparés :
    réalisé (exécuté), possibilité théorique (sommet observé APRÈS coup, jamais garanti vendable), et rien d'autre :
    aucun contrefactuel n'est inventé ici (les simulations contrefactuelles relèvent du laboratoire)."""
    clos = [o for o in b["operations"] if o["cloturee"] and o["resultat_net_eur"] is not None]
    bonnes: list[dict[str, str]] = []
    mauvaises: list[dict[str, str]] = []
    for o in sorted(clos, key=lambda x: -(x["resultat_net_eur"] or 0))[:3]:
        if o["resultat_net_eur"] > 0:
            bonnes.append({"type": "meilleur achat", "marche": o["marche"],
                           "texte": f"{o['marche']} : {_e(o['resultat_net_eur'])} net ({_p(o['rendement_net'] or 0)}), "
                                    f"stratégie {o['strategie']}"})
    for o in clos:
        if o["gain_max_net"] is not None and o["rendement_net"] is not None and o["gain_max_net"] > 0.01 \
                and o["rendement_net"] >= 0.6 * o["gain_max_net"]:
            bonnes.append({"type": "bénéfice correctement sécurisé", "marche": o["marche"],
                           "texte": f"{o['marche']} : {_p(o['rendement_net'])} encaissés sur un sommet à "
                                    f"{_p(o['gain_max_net'])} (sommet observé après coup)"})
        if (o["abandonne_depuis_sommet"] or 0) >= 0.02 and (o["gain_max_net"] or 0) >= 0.01:
            mauvaises.append({"type": "bénéfice insuffisamment sécurisé", "marche": o["marche"],
                              "texte": f"{o['marche']} : sommet à {_p(o['gain_max_net'])}, vente à "
                                       f"{_p(o['rendement_net'])} — {_e(o['abandonne_eur'], False)} rendus depuis le sommet "
                                       "(un sommet n'est jamais garanti vendable)"})
        if o["resultat_net_eur"] < 0 and "stop" in (o["motif_vente"] or "") and (o["gain_max_net"] or 0) < 0.005:
            mauvaises.append({"type": "mauvais signal", "marche": o["marche"],
                              "texte": f"{o['marche']} : jamais monté au-dessus de l'équilibre, stop à "
                                       f"{_p(o['rendement_net'])} — le stop a limité la perte à {_e(o['resultat_net_eur'])}"})
            bonnes.append({"type": "perte limitée par la protection", "marche": o["marche"],
                           "texte": f"{o['marche']} : sortie au stop, perte contenue à {_e(o['resultat_net_eur'])}"})
        brut = (o["resultat_net_eur"] or 0) + (o["frais_eur"] or 0)
        if o["frais_eur"] and brut > 0 and o["frais_eur"] >= 0.5 * brut:
            mauvaises.append({"type": "frais excessifs", "marche": o["marche"],
                              "texte": f"{o['marche']} : {_e(o['frais_eur'], False)} de frais pour {_e(brut, False)} de gain brut"})
    f = b["finances"]
    for i in b.get("incidents") or []:
        mauvaises.append({"type": "problème technique", "marche": "", "texte": f"{i['heure']} — {i['type']} : {i['message'][:120]}"})
    abandon_total = sum(o["abandonne_eur"] or 0 for o in clos if (o["gain_max_net"] or 0) >= 0.01)
    a = b["activite"]
    if a["signaux_refuses"]:
        bonnes.append({"type": "opportunités refusées", "marche": "",
                       "texte": f"{a['signaux_refuses']} signaux refusés par les gardes (motif principal : "
                                f"{(a['refus_principaux'] or [{'motif': '—'}])[0]['motif']}) ; leur issue n'est jugée "
                                "qu'à horizon fixé par le suivi des refus"})
    resume = []
    if f["performance_eur"] is not None:
        resume.append(f"journée {'positive' if f['performance_eur'] > 0 else 'négative' if f['performance_eur'] < 0 else 'neutre'} : "
                      f"{_e(f['performance_eur'])} ({_p(f['performance_pct'] or 0)}) sur un capital fictif")
    if not clos:
        resume.append("aucune position clôturée aujourd'hui")
    if abandon_total > 0:
        resume.append(f"{_e(abandon_total, False)} rendus depuis les sommets observés après coup (théorique)")
    return {"bonnes": bonnes[:8], "mauvaises": mauvaises[:8], "abandon_total_eur": round(abandon_total, 2),
            "resume": resume,
            "avertissement": "les sommets sont observés rétrospectivement : le robot n'aurait pas forcément pu vendre "
                             "à ce prix (liquidité, délai, frais). Réalisé, théorique et contrefactuel sont séparés."}

"""PATCH 14 (dernière correction) — APPRENTISSAGE PERSISTANT des observateurs expérimentaux.

- Résultats (signaux étudiés, réussites, échecs, configurations testées) : table `apprentissage` de engine.db, une
  ligne par résultat, identifiant UNIQUE (INSERT OR IGNORE) -> jamais de doublon, même après une reprise.
- État courant (portefeuilles virtuels 100 € / 500 €, positions virtuelles, suivis, surveillance après vente) :
  instantané JSON dans la table kv (`observateurs_etat`), écrit à chaque cycle du moteur et relu au démarrage.
- engine.db est déjà incluse dans les sauvegardes chiffrées (scripts/sauvegarde_auto.sh) : ces données aussi.
- Signaux virtuels EN COURS au moment d'un arrêt : NON restaurés (leur trajectoire a des trous ; les compléter
  inventerait des résultats — règle : ne jamais reconstituer ce qui a été manqué).
Aucun seuil de validation n'est modifié ici ; rien ne touche au trading réel.
"""
from __future__ import annotations

import json
import logging
from dataclasses import asdict
from typing import Any

from ..execution.sortie_dynamique import Rachat, SuiviDynamique

log = logging.getLogger("nelyqor.apprentissage")
CLE_KV = "observateurs_etat"
CLE_COURBES = "adaptatif_courbes"   # PATCH 14 (accueil) : valeurs relevées des portefeuilles virtuels (affichage)
VERSION = 1


_ECRITS: dict[int, set[str]] = {}   # identifiants déjà écrits par base (évite de réécrire à chaque cycle)


def enregistrer(db: Any, source: str, ident: str, cle: str, marche: str | None, ts: int, resultat: float,
                details: dict[str, Any]) -> None:
    deja = _ECRITS.setdefault(id(db), set())
    if f"{source}:{ident}" in deja:
        return
    deja.add(f"{source}:{ident}")
    db.exec("INSERT OR IGNORE INTO apprentissage(id,source,cle,marche,ts,resultat,details) VALUES(?,?,?,?,?,?,?)",
            (f"{source}:{ident}", source, cle, marche, int(ts), float(resultat), json.dumps(details, default=str)))


def charger(db: Any, source: str, limite: int = 200_000) -> list[dict[str, Any]]:
    return [dict(r) for r in db.q("SELECT id, cle, marche, ts, resultat, details FROM apprentissage WHERE source=? "
                                      "ORDER BY ts LIMIT ?", (source, limite))]


def statistiques(db: Any) -> list[dict[str, Any]]:
    """Statistiques conservées par source et configuration : nombre, moyenne, réussites, échecs, période."""
    return [dict(r) for r in db.q(
        "SELECT source, cle, COUNT(*) n, AVG(resultat) moyenne, SUM(resultat > 0) reussites, SUM(resultat <= 0) echecs, "
        "MIN(ts) debut, MAX(ts) fin FROM apprentissage GROUP BY source, cle ORDER BY source, cle")]


# ------------------------------------------------------------------ instantané / restauration
def instantane(adaptatif: Any, sorties: Any, anticipation: Any) -> dict[str, Any]:
    out: dict[str, Any] = {"version": VERSION}
    if adaptatif is not None:
        out["adaptatif"] = {
            "portefeuilles": {k: {"capital": p.capital, "especes": p.especes, "positions": p.positions,
                                  "journal": p.journal[-500:], "frais_total": p.frais_total}
                              for k, p in adaptatif.portefeuilles.items()},
            "suivis": [[k[0], k[1], asdict(v)] for k, v in adaptatif.suivis.items()],
            "ventes": [[k[0], k[1], v] for k, v in adaptatif.ventes.items()]}
    if sorties is not None:
        out["sorties"] = {
            "suivis": {k: {**{x: y for x, y in v.items() if x != "suivi"}, "suivi": asdict(v["suivi"])}
                       for k, v in sorties.suivis.items()},
            "apres_vente": {k: {**{x: y for x, y in v.items() if x != "rachat"}, "rachat": asdict(v["rachat"])}
                            for k, v in sorties.apres_vente.items()},
            "comparaisons": sorties.comparaisons[-300:], "apprentissage": sorties.apprentissage[-300:],
            "expo": sorties.expo}
    if anticipation is not None:
        out["anticipation"] = {"clos": anticipation.clos[-500:], "pause": [[k[0], k[1], v] for k, v in anticipation.pause.items()]}
    return out


def restaurer(db: Any, adaptatif: Any, sorties: Any, anticipation: Any) -> dict[str, int]:
    """Relit l'apprentissage (table) et l'état (kv). Ne lève jamais : une donnée illisible est ignorée et signalée."""
    bilan = {"resultats_adaptatifs": 0, "portefeuilles": 0, "positions_suivies": 0, "fiches": 0}
    if adaptatif is not None:
        app = adaptatif.apprentissage
        rappel, app.enregistrer = app.enregistrer, None           # restauration : rien n'est réécrit
        for r in charger(db, "adaptatif"):
            if app.ajouter(r["cle"], float(r["resultat"]), r["id"].split(":", 1)[1]):
                bilan["resultats_adaptatifs"] += 1
        app.enregistrer = rappel
    try:
        e = db.kv_get(CLE_KV) or {}
    except Exception:  # noqa: BLE001
        log.warning("état des observateurs illisible : ignoré")
        e = {}
    try:
        a = e.get("adaptatif") or {}
        if adaptatif is not None and a:
            for k, p in (a.get("portefeuilles") or {}).items():
                if k in adaptatif.portefeuilles:
                    pf = adaptatif.portefeuilles[k]
                    pf.especes, pf.positions = float(p["especes"]), dict(p.get("positions") or {})
                    pf.journal, pf.frais_total = list(p.get("journal") or []), float(p.get("frais_total") or 0)
                    bilan["portefeuilles"] += 1
            adaptatif.suivis = {(n, m): SuiviDynamique(**d) for n, m, d in a.get("suivis") or []
                                if m in adaptatif.portefeuilles.get(n, _Vide()).positions}
            adaptatif.ventes = {(n, m): int(t) for n, m, t in a.get("ventes") or []}
        if adaptatif is not None:   # historique des valeurs et date de démarrage : conservés tels quels, jamais recréés
            c = db.kv_get(CLE_COURBES) or {}
            adaptatif.courbes = {k: {x: list(v.get(x) or []) for x in ("min", "h", "j")}
                                 for k, v in (c.get("courbes") or {}).items() if k in adaptatif.portefeuilles}
            adaptatif.debut_ms = {k: v for k, v in (c.get("debut_ms") or {}).items() if k in adaptatif.portefeuilles}
            adaptatif.debut_note = dict(c.get("debut_note") or {})
        s = e.get("sorties") or {}
        if sorties is not None and s:
            sorties.suivis = {k: {**v, "suivi": SuiviDynamique(**v["suivi"])} for k, v in (s.get("suivis") or {}).items()}
            sorties.apres_vente = {k: {**v, "rachat": Rachat(**v["rachat"])} for k, v in (s.get("apres_vente") or {}).items()}
            sorties.comparaisons = list(s.get("comparaisons") or [])
            sorties.apprentissage = list(s.get("apprentissage") or [])
            sorties.expo = dict(s.get("expo") or {})
            bilan["positions_suivies"] = len(sorties.suivis)
            bilan["fiches"] = len(sorties.apprentissage)
        n = e.get("anticipation") or {}
        if anticipation is not None and n:
            anticipation.clos = list(n.get("clos") or [])
            anticipation.pause = {(m, k): int(t) for m, k, t in n.get("pause") or []}
    except Exception:  # noqa: BLE001 — une reprise partielle vaut mieux qu'un moteur bloqué
        log.warning("état des observateurs partiellement restauré")
    return bilan


def publier_courbes(db: Any, now: int, adaptatif: Any, deja: int) -> int:
    """Écrit l'historique des valeurs (au plus une fois par minute : seulement s'il a changé). Renvoie la version écrite."""
    if adaptatif is None or adaptatif.version_courbes == deja:
        return deja
    db.kv_set(CLE_COURBES, adaptatif.courbes_etat(), now)
    return adaptatif.version_courbes


def sauver(db: Any, now: int, adaptatif: Any, sorties: Any, anticipation: Any) -> None:
    """Instantané de l'état + résultats terminés des sorties dynamiques et de l'anticipation (dédupliqués)."""
    snap = instantane(adaptatif, sorties, anticipation)
    if adaptatif is None:   # PATCH 15 : portefeuilles adaptatifs ARRÊTÉS — leur dernier état est conservé tel quel
        prec = db.kv_get(CLE_KV) or {}
        if isinstance(prec, dict) and prec.get("adaptatif") is not None:
            snap["adaptatif"] = prec["adaptatif"]
    db.kv_set(CLE_KV, snap, now)
    if sorties is not None:
        for c in sorties.comparaisons:
            enregistrer(db, "sorties_dynamiques", f"{c['cle']}|{c['ts']}", c.get("strategie") or "?", c["cle"].split("|")[-1],
                        c["ts"], c["rendement_sortie_dynamique"] - c["rendement_regles_actuelles"], c)
        for f in sorties.apprentissage:
            h1 = (f.get("evolution") or {}).get("3600")
            enregistrer(db, "ventes_dynamiques", f"{f['marche']}|{f['t_vente']}", f.get("strategie") or "?", f["marche"],
                        int(f["t_vente"]) * 1000, -h1 if h1 is not None else 0.0, f)
    if anticipation is not None:
        for c in anticipation.clos:
            enregistrer(db, "anticipation", c["id"], c["methode"], c["marche"], int(now), c["rendement"], c)


class _Vide:
    positions: dict[str, Any] = {}

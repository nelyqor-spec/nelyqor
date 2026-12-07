"""PATCH 23 — Suivi EXPÉRIMENTAL des signaux d'achat refusés (observation seule, simulation).

Pour chaque signal refusé : marché, date et heure, prix d'achat disponible (meilleure offre de vente), stratégie,
indicateurs CONNUS au moment de la décision, motif exact. Puis le prix de vente disponible (meilleure offre d'achat)
5, 15, 30, 60 et 240 minutes plus tard, et le résultat hypothétique d'un achat suivi d'une vente à cet horizon :

    net = vente × (1 − glissement) × (1 − frais) / (achat × (1 + glissement) × (1 + frais)) − 1

avec les frais preneur de Bitvavo à l'achat ET à la vente ; l'écart de prix est compris (achat à l'offre de vente,
vente à l'offre d'achat). Ce n'est PAS la stratégie réelle (pas de stop ni de sortie de la stratégie) : une sortie à
horizon fixe, publiée comme telle.

Garanties :
- aucun effet sur les décisions, les seuils, les stratégies ni le portefeuille ;
- aucune donnée future : chaque prix est relevé au moment où il est observé, jamais reconstitué ; un horizon relevé
  trop tard (moteur arrêté) reste « non observé » au lieu d'utiliser un autre prix ;
- un même signal (marché, stratégie, bougie) n'est compté qu'une fois, même s'il est réévalué chaque minute ;
- stockage borné : les signaux terminés alimentent un cumul par motif, puis les plus anciens sont retirés.
"""
from __future__ import annotations

from typing import Any

from .explication import INFORMATIF, _main_motif

MIN_MS = 60_000
HORIZONS_MIN = (5, 15, 30, 60, 240)
GLISSEMENT = 0.001
MAX_SIGNAUX = 600


def _tolerance_ms(h_min: int) -> int:
    """Un horizon n'est relevé que dans cette fenêtre après l'échéance (sinon « non observé ») : max(2 min, 20 %)."""
    return max(2 * MIN_MS, int(0.2 * h_min * MIN_MS))


INDICATEURS = ("t_statistique", "seuil_t", "esperance_nette", "ecart_type", "n_signaux_independants",
               "cout_aller_retour", "spread_bps", "regime", "horizon", "profil")


def nouvel_etat() -> dict[str, Any]:
    return {"version": 1, "signaux": [], "cumul": {}, "debut_ms": None}


def net_hypothetique(achat: float, vente: float, frais: float, glissement: float = GLISSEMENT) -> float:
    return vente * (1 - glissement) * (1 - frais) / (achat * (1 + glissement) * (1 + frais)) - 1


def _raison_exacte(reasons: list[str]) -> str:
    utiles = [r for r in reasons if not any(f in r.lower() for f in INFORMATIF)] or list(reasons)
    return utiles[-1] if utiles else "aucune raison publiée"


def enregistrer(etat: dict[str, Any], now_ms: int, entrees: list[dict[str, Any]], frais: float) -> int:
    """Ajoute les signaux REFUSÉS de ce cycle (une seule fois par marché, stratégie et bougie)."""
    if etat.get("debut_ms") is None:
        etat["debut_ms"] = now_ms
    vus = {s["cle"] for s in etat["signaux"]}
    n = 0
    for e in entrees:
        if e.get("strategy") in (None, "-") or (e.get("action") == "acheter" and e.get("accepted")):
            continue
        ask, bid = e.get("prix_achat"), e.get("prix_vente")
        if not ask or ask <= 0:
            continue                       # sans prix d'achat observé, aucun résultat hypothétique honnête
        cle = f"{e['market']}|{e['strategy']}|{e.get('bougie_ms')}"
        if cle in vus:
            continue
        reasons = [str(x) for x in (e.get("reasons") or [])]
        code, lib = _main_motif(reasons)
        ind = {k: e["indicateurs"][k] for k in INDICATEURS if k in (e.get("indicateurs") or {})}
        for k in ("risk", "edge", "confidence"):
            if e.get(k) is not None:
                ind[k] = e[k]
        etat["signaux"].append({
            "cle": cle, "marche": e["market"], "strategie": e["strategy"], "ts": now_ms,
            "bougie_ms": e.get("bougie_ms"), "prix_achat": float(ask), "prix_vente_initial": float(bid) if bid else None,
            "frais": float(frais), "motif": code, "motif_libelle": lib, "raison": _raison_exacte(reasons)[:240],
            "indicateurs": ind, "horizons": {}, "statut": "en cours"})
        vus.add(cle)
        n += 1
    return n


def _classer(s: dict[str, Any]) -> str:
    """Jugement à l'horizon le plus long OBSERVÉ (240 min de préférence) : net > 0 après coûts = opportunité
    potentiellement manquée ; sinon bon refus. Un seul signal ne prouve rien : voir le cumul par motif."""
    for h in reversed(HORIZONS_MIN):
        v = s["horizons"].get(str(h))
        if v and v.get("net") is not None:
            return "opportunité potentiellement manquée" if v["net"] > 0 else "bon refus"
    return "non observé"


def observer(etat: dict[str, Any], now_ms: int, prix_vente: dict[str, float]) -> int:
    """Relève les horizons échus avec le prix de vente COURANT (offre d'achat) ; termine les signaux complets."""
    n = 0
    for s in etat["signaux"]:
        if s["statut"] != "en cours":
            continue
        for h in HORIZONS_MIN:
            k = str(h)
            if k in s["horizons"]:
                continue
            echeance = s["ts"] + h * MIN_MS
            if now_ms < echeance:
                break
            bid = prix_vente.get(s["marche"])
            if now_ms - echeance > _tolerance_ms(h) or not bid or bid <= 0:
                if now_ms - echeance > _tolerance_ms(h):
                    s["horizons"][k] = {"net": None, "note": "non observé (relevé hors délai)"}
                    n += 1
                continue
            s["horizons"][k] = {"prix_vente": float(bid), "releve_ms": now_ms,
                                "net": round(net_hypothetique(s["prix_achat"], float(bid), s["frais"]), 6)}
            n += 1
        if all(str(h) in s["horizons"] for h in HORIZONS_MIN):
            s["statut"] = _classer(s)
            _cumuler(etat, s)
    _borner(etat)
    return n


def _cumuler(etat: dict[str, Any], s: dict[str, Any]) -> None:
    c = etat["cumul"].setdefault(s["motif"], {"libelle": s["motif_libelle"], "n": 0, "manquees": 0, "bons_refus": 0,
                                              "non_observes": 0, "somme_net": {}, "n_net": {}})
    c["n"] += 1
    c["manquees"] += s["statut"] == "opportunité potentiellement manquée"
    c["bons_refus"] += s["statut"] == "bon refus"
    c["non_observes"] += s["statut"] == "non observé"
    for h, v in s["horizons"].items():
        if v.get("net") is not None:
            c["somme_net"][h] = c["somme_net"].get(h, 0.0) + v["net"]
            c["n_net"][h] = c["n_net"].get(h, 0) + 1


def _borner(etat: dict[str, Any]) -> None:
    sig = etat["signaux"]
    if len(sig) <= MAX_SIGNAUX:
        return
    # retire d'abord les plus anciens TERMINÉS (déjà dans le cumul), puis, en dernier recours, les plus anciens
    termines = [i for i, s in enumerate(sig) if s["statut"] != "en cours"]
    trop = len(sig) - MAX_SIGNAUX
    retirer = set(termines[:trop])
    reste = [i for i in range(len(sig)) if i not in retirer]
    retirer.update(reste[: trop - len(retirer)])
    etat["signaux"] = [s for i, s in enumerate(sig) if i not in retirer]


def resume(etat: dict[str, Any]) -> dict[str, Any]:
    """Synthèse publiée : par motif, part des opportunités potentiellement manquées et résultat moyen par horizon."""
    par_motif = []
    for code, c in sorted(etat["cumul"].items(), key=lambda kv: -kv[1]["n"]):
        moy = {h: round(c["somme_net"][h] / c["n_net"][h], 6) for h in c["somme_net"] if c["n_net"].get(h)}
        juges = c["manquees"] + c["bons_refus"]
        par_motif.append({"motif": code, "libelle": c["libelle"], "n": c["n"], "manquees": c["manquees"],
                          "bons_refus": c["bons_refus"], "non_observes": c["non_observes"],
                          "part_manquees": round(c["manquees"] / juges, 4) if juges else None,
                          "net_moyen_par_horizon": moy})
    sig = etat["signaux"]
    return {"debut_ms": etat.get("debut_ms"), "n_suivis": len(sig),
            "n_en_cours": sum(s["statut"] == "en cours" for s in sig),
            "n_termines_cumul": sum(c["n"] for c in etat["cumul"].values()), "par_motif": par_motif,
            "horizons_min": list(HORIZONS_MIN),
            "methode": ("achat hypothétique à la meilleure offre de vente au moment du refus, vente à la meilleure offre "
                        "d'achat à l'horizon ; frais preneur à l'achat et à la vente, glissement 0,10 % par ordre ; "
                        "sortie à horizon fixe, sans stop : ce n'est pas le résultat qu'aurait eu la stratégie"),
            "avertissement": ("Observation seulement : aucune stratégie, aucun seuil ni aucune protection n'est modifié "
                              "à partir de ce suivi. Une « opportunité potentiellement manquée » isolée ne prouve rien ; "
                              "seul un cumul suffisant par motif est interprétable.")}

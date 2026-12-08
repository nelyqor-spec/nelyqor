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

PATCH 27 — correction d'un défaut de comparaison (constaté le 2026-12-07) : la version 1 jugeait chaque signal à
« l'horizon le plus long OBSERVÉ » — 240 min pour l'un, 5 min pour un autre si l'horizon long n'avait pas été relevé
(moteur arrêté, prix absent). Les décomptes « manquées / bons refus » mélangeaient donc des horizons différents.
Désormais (version 2) :
- tout signal est jugé à UN horizon identique fixé à l'avance (HORIZON_JUGEMENT_MIN = 240 min) ;
- trois classes : « bon refus » (net ≤ 0 après frais à 240 min), « mauvais refus » (net > 0), « non évaluable »
  (prix exécutable absent ou relevé hors délai à 240 min) — un horizon plus court ne remplace JAMAIS l'horizon de
  jugement ;
- les cumuls par motif, par raison exacte et par stratégie ne comptent que des jugements à cet horizon ;
- les cumuls de la version 1 sont ARCHIVÉS à part (``cumul_v1_horizons_mixtes``), marqués non fiables, et ne servent
  à rien ; les signaux encore conservés sont rejugés avec la règle de la version 2 ;
- un nouveau signal sur le même marché et la même stratégie (autre bougie) est suivi pour lui-même et relié au
  précédent (« nouvelle occurrence », par exemple après une reconsolidation) : il n'hérite d'aucun jugement.
"""
from __future__ import annotations

from typing import Any

from . import contrefactuel as CF
from .explication import INFORMATIF, _main_motif

MIN_MS = 60_000
HORIZONS_MIN = (5, 15, 30, 60, 240)
HORIZON_JUGEMENT_MIN = 240          # PATCH 27 : horizon UNIQUE de jugement, fixé à l'avance
GLISSEMENT = 0.001
MAX_SIGNAUX = 600
VERSION = 2
BON, MAUVAIS, NON_EVALUABLE = "bon refus", "mauvais refus", "non évaluable"


def _tolerance_ms(h_min: int) -> int:
    """Un horizon n'est relevé que dans cette fenêtre après l'échéance (sinon « non observé ») : max(2 min, 20 %)."""
    return max(2 * MIN_MS, int(0.2 * h_min * MIN_MS))


INDICATEURS = ("t_statistique", "seuil_t", "esperance_nette", "ecart_type", "n_signaux_independants",
               "cout_aller_retour", "spread_bps", "regime", "horizon", "profil")


def nouvel_etat() -> dict[str, Any]:
    return {"version": VERSION, "signaux": [], "cumul": {}, "cumul_raisons": {}, "cumul_strategies": {},
            "debut_ms": None}


def migrer(etat: dict[str, Any]) -> dict[str, Any]:
    """Version 1 -> 2 : cumuls archivés (horizons mixtes, non fiables), signaux conservés rejugés à 240 min."""
    if int(etat.get("version") or 1) >= VERSION:
        return etat
    etat["cumul_v1_horizons_mixtes"] = {"cumul": etat.get("cumul") or {}, "fiable": False,
                                        "note": "jugements à des horizons différents (défaut corrigé au PATCH 27) : "
                                                "archivés pour mémoire, jamais utilisés"}
    etat["cumul"], etat["cumul_raisons"], etat["cumul_strategies"] = {}, {}, {}
    for s in etat.get("signaux") or []:
        if s.get("statut") != "en cours":
            s["statut_v1"] = s.get("statut")
            s["statut"] = _classer(s)
            _cumuler(etat, s)
    etat["version"] = VERSION
    return etat


def net_hypothetique(achat: float, vente: float, frais: float, glissement: float = GLISSEMENT) -> float:
    return vente * (1 - glissement) * (1 - frais) / (achat * (1 + glissement) * (1 + frais)) - 1


def _raison_exacte(reasons: list[str]) -> str:
    utiles = [r for r in reasons if not any(f in r.lower() for f in INFORMATIF)] or list(reasons)
    return utiles[-1] if utiles else "aucune raison publiée"


def enregistrer(etat: dict[str, Any], now_ms: int, entrees: list[dict[str, Any]], frais: float,
                atr: dict[str, float | None] | None = None) -> int:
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
        prec = next((x for x in reversed(etat["signaux"]) if x["marche"] == e["market"]
                     and x["strategie"] == e["strategy"]), None)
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
            "indicateurs": ind, "horizons": {}, "statut": "en cours",
            # PATCH 28 : stop initial du moteur (2,5 ATR 1 h CONNUS au moment du refus), pour le contrefactuel
            "atr_1h": (atr or {}).get(e["market"]),
            "stop_contrefactuel": CF.stop_initial(float(ask), (atr or {}).get(e["market"])),
            "occurrence_precedente": ({"ts": prec["ts"], "prix_achat": prec["prix_achat"],
                                       "ecart_prix": round(float(ask) / prec["prix_achat"] - 1, 6)}
                                      if prec is not None else None)})
        vus.add(cle)
        n += 1
    return n


def _classer(s: dict[str, Any]) -> str:
    """Jugement à l'horizon UNIQUE de 240 min (jamais un horizon plus court) : net > 0 après frais et prix
    exécutables = mauvais refus ; net ≤ 0 = bon refus ; horizon non relevé = non évaluable. Un seul signal ne prouve
    rien : voir les cumuls."""
    v = s["horizons"].get(str(HORIZON_JUGEMENT_MIN))
    if not v or v.get("net") is None:
        return NON_EVALUABLE
    return MAUVAIS if v["net"] > 0 else BON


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
    """Cumuls par motif, par raison exacte et par stratégie : seuls des jugements au MÊME horizon y entrent ; le
    résultat moyen par horizon est publié séparément pour chaque horizon (jamais mélangé)."""
    for cle_cumul, cle, lib in (("cumul", s["motif"], s["motif_libelle"]),
                                ("cumul_raisons", s.get("raison") or "aucune raison publiée", s.get("raison") or ""),
                                ("cumul_strategies", s["strategie"], s["strategie"])):
        table = etat.setdefault(cle_cumul, {})
        if cle_cumul == "cumul_raisons" and cle not in table and len(table) >= 200:
            cle, lib = "autres raisons", "autres raisons (au-delà de 200 raisons distinctes)"
        c = table.setdefault(cle, {"libelle": lib[:240], "n": 0, "mauvais_refus": 0, "bons_refus": 0,
                                   "non_evaluables": 0, "somme_net": {}, "n_net": {}})
        c["n"] += 1
        c["mauvais_refus"] += s["statut"] == MAUVAIS
        c["bons_refus"] += s["statut"] == BON
        c["non_evaluables"] += s["statut"] == NON_EVALUABLE
        if s["statut"] == NON_EVALUABLE:
            continue          # un signal non évaluable à 240 min n'alimente aucune moyenne
        for h, v in s["horizons"].items():
            if v.get("net") is not None:
                c["somme_net"][h] = c["somme_net"].get(h, 0.0) + v["net"]
                c["n_net"][h] = c["n_net"].get(h, 0) + 1


def contrefactuels(etat: dict[str, Any], fournisseur: Any, now_ms: int, limite: int = 50) -> int:
    """PATCH 28 : rentabilité CONTREFACTUELLE (stop, sorties, frais, écart, glissement) de chaque signal refusé
    terminé, calculée une fois sur les bougies 5 min réelles, puis CUMULÉE par motif (le cumul survit au bornage).
    `fournisseur` : CF.Fournisseur (tampon du moteur, puis bougies publiques relues pour un refus plus ancien)."""
    n = 0
    for s in etat["signaux"]:
        if n >= limite:
            break
        if s["statut"] == "en cours" or "contrefactuel" in s:
            continue
        if now_ms < s["ts"] + (CF.SORTIES[CF.SORTIE_JUGEMENT] + 10) * MIN_MS:
            continue
        b = CF.preparer(s, s["prix_achat"], s["marche"], s["ts"], fournisseur)
        if b is False:
            continue
        cf = CF.simuler(s["prix_achat"], s["ts"], b, s.get("stop_contrefactuel"), s.get("atr_1h"),  # type: ignore[arg-type]
                        frais=s["frais"], prix_executable=True)
        s["contrefactuel"] = cf
        table = etat.setdefault("cumul_contrefactuel", {})
        for cle in (s["motif"], "toutes"):
            c = table.setdefault(cle, {"libelle": s["motif_libelle"] if cle != "toutes" else "tous les refus",
                                       "n": 0, "evalues": 0, "sorties": {}})
            c["n"] += 1
            if cf.get("statut") != "évalué":
                continue
            c["evalues"] += 1
            for nom, r in cf["sorties"].items():
                if r.get("net") is None:
                    continue
                x = c["sorties"].setdefault(nom, {"n": 0, "gagnants": 0, "somme_net": 0.0, "somme_carres": 0.0,
                                                  "stops": 0})
                x["n"] += 1
                x["gagnants"] += r["net"] > 0
                x["somme_net"] += r["net"]
                x["somme_carres"] += r["net"] ** 2
                x["stops"] += r.get("sortie") == "stop"
        n += 1
    return n


def synthese_contrefactuelle(etat: dict[str, Any]) -> list[dict[str, Any]]:
    """Cumul contrefactuel par motif : gagnants après frais, résultat moyen, t, probabilité que la part de gagnants
    soit due au hasard (50 %). Conclusion seulement à partir de 30 signaux évalués."""
    out = []
    for cle, c in sorted((etat.get("cumul_contrefactuel") or {}).items(), key=lambda kv: -kv[1]["n"]):
        sorties = {}
        for nom, x in c["sorties"].items():
            m = x["somme_net"] / x["n"]
            var = (x["somme_carres"] - x["n"] * m * m) / (x["n"] - 1) if x["n"] > 1 else 0.0
            t = m / (var / x["n"]) ** 0.5 if var > 0 else None
            sorties[nom] = {"n": x["n"], "gagnants": x["gagnants"], "part_gagnants": round(x["gagnants"] / x["n"], 4),
                            "net_moyen": round(m, 6), "t": round(t, 2) if t is not None else None,
                            "resultat_pour_100_eur_par_signal": round(x["somme_net"] * 100, 2), "stops_touches": x["stops"],
                            "p_hasard_part_gagnants": CF.p_binomiale(x["gagnants"], x["n"])}
        j = sorties.get(CF.SORTIE_JUGEMENT, {})
        conclusion = ("aucun signal évaluable" if not j else
                      f"trop peu de signaux évalués ({j['n']} < 30) : aucune conclusion possible" if j["n"] < 30 else
                      "occasions rentables en moyenne après frais (à confirmer)" if j["net_moyen"] > 0 and (j["t"] or 0) > 2
                      else "pas d'occasion rentable démontrée")
        out.append({"motif": cle, "libelle": c["libelle"], "n": c["n"], "evalues": c["evalues"], "sorties": sorties,
                    "conclusion": conclusion})
    return out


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


def _synthese(table: dict[str, Any], limite: int = 50) -> list[dict[str, Any]]:
    out = []
    for code, c in sorted(table.items(), key=lambda kv: -kv[1]["n"])[:limite]:
        moy = {h: round(c["somme_net"][h] / c["n_net"][h], 6) for h in c["somme_net"] if c["n_net"].get(h)}
        juges = c["mauvais_refus"] + c["bons_refus"]
        out.append({"cle": code, "libelle": c["libelle"], "n": c["n"], "mauvais_refus": c["mauvais_refus"],
                    "bons_refus": c["bons_refus"], "non_evaluables": c["non_evaluables"],
                    "part_mauvais_refus": round(c["mauvais_refus"] / juges, 4) if juges else None,
                    "conclusion_possible": juges >= 30,
                    "net_moyen_par_horizon": moy})
    return out


def resume(etat: dict[str, Any]) -> dict[str, Any]:
    """Synthèse publiée : par motif, par raison exacte et par stratégie, jugements à 240 min seulement."""
    sig = etat["signaux"]
    return {"version": VERSION, "debut_ms": etat.get("debut_ms"), "n_suivis": len(sig),
            "n_en_cours": sum(s["statut"] == "en cours" for s in sig),
            "n_termines_cumul": sum(c["n"] for c in etat["cumul"].values()),
            "horizon_jugement_min": HORIZON_JUGEMENT_MIN, "horizons_min": list(HORIZONS_MIN),
            "par_motif": [{**x, "motif": x["cle"]} for x in _synthese(etat["cumul"])],
            "par_raison": _synthese(etat.get("cumul_raisons") or {}, 30),
            "par_strategie": _synthese(etat.get("cumul_strategies") or {}),
            "nouvelles_occurrences": sum(1 for s in sig if s.get("occurrence_precedente")),
            "contrefactuel": {"par_motif": synthese_contrefactuelle(etat),
                              "methode": CF.__doc__.strip().split("\n\n", 1)[1] if CF.__doc__ else "",
                              "jugement": CF.SORTIE_JUGEMENT},
            "archive_v1": ("cumuls de la version 1 archivés (horizons mixtes, non fiables, inutilisés)"
                           if etat.get("cumul_v1_horizons_mixtes") else None),
            "methode": ("achat hypothétique à la meilleure offre de vente au moment du refus, vente à la meilleure offre "
                        "d'achat à l'horizon ; frais preneur à l'achat et à la vente, glissement 0,10 % par ordre ; "
                        f"JUGEMENT à {HORIZON_JUGEMENT_MIN} min pour tous les signaux (horizon fixé à l'avance) ; "
                        "sortie à horizon fixe, sans stop : ce n'est pas le résultat qu'aurait eu la stratégie"),
            "avertissement": ("Observation seulement : aucune stratégie, aucun seuil ni aucune protection n'est modifié "
                              "à partir de ce suivi. Un « mauvais refus » isolé ne prouve rien ; un cumul n'est "
                              "interprétable qu'à partir de 30 signaux jugés."),
            "apprentissage": "aucun entraînement automatique : seules les synthèses de la version 2 sont publiées"}

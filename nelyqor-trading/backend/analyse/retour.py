"""Retour d'expérience sur les transactions TERMINÉES de la simulation : réussites, pertes normales et erreurs.

Une transaction perdante n'est pas forcément une erreur. Chaque aller-retour est comparé à ce que la stratégie
ANNONÇAIT au moment de l'achat (espérance nette et dispersion de ses signaux passés, frais compris, enregistrées dans
la décision d'achat) :
- gain                                       -> « réussite » (au-delà de 2 écarts-types : « chance probable ») ;
- perte dans la dispersion annoncée (z >= -2) -> « perte normale » : l'aléa prévu par la stratégie, PAS une erreur ;
- perte au-delà de 2 écarts-types (z < -2)    -> « perte anormale », avec sa cause la plus probable :
    * frais et glissement très supérieurs à l'estimation, alors que le mouvement de prix était favorable
      -> « erreur d'exécution » ;
    * vente au stop nettement sous le niveau prévu (trou de cotation) -> « glissement au stop » ;
    * sinon -> « hypothèse invalidée » : le marché s'est écarté de l'historique de la stratégie.
Sans décision d'achat retrouvée (purgée après 90 jours), seul le signe du résultat est connu.

Lecture seule du journal. Les leçons sont des CONSTATS pour le propriétaire et pour le laboratoire : aucune stratégie
active n'est modifiée automatiquement.
"""
from __future__ import annotations

import json
from collections import defaultdict
from typing import Any

from ..learning.bilan import Trade

REUSSITE, CHANCE, NORMALE, EXECUTION, GAP, HYPOTHESE, INCONNUE = (
    "reussite", "reussite_chance", "perte_normale", "erreur_execution", "glissement_stop", "hypothese_invalidee",
    "sans_reference")
LIBELLES = {
    REUSSITE: "Réussite", CHANCE: "Réussite au-delà de l'attendu (chance probable)",
    NORMALE: "Perte normale : aléa prévu par la stratégie, pas une erreur",
    EXECUTION: "Erreur d'exécution : frais ou glissement trop élevés",
    GAP: "Glissement au stop (trou de cotation)",
    HYPOTHESE: "Hypothèse invalidée : marché différent de l'historique de la stratégie",
    INCONNUE: "Référence de décision indisponible",
}
ERREURS = {EXECUTION, GAP, HYPOTHESE}


def _decision(db: Any, t: Trade) -> dict[str, Any] | None:
    r = db.one("SELECT ts, details FROM decisions WHERE mode='simulation' AND market=? AND action='acheter' AND "
               "accepted=1 AND hypothetical=0 AND ts BETWEEN ? AND ? ORDER BY ts DESC LIMIT 1",
               (t.market, t.entry_ts - 20 * 60_000, t.entry_ts + 1_000))
    if r is None:
        return None
    try:
        d = json.loads(r["details"] or "{}")
    except ValueError:
        return None
    return d if isinstance(d, dict) else None


def _exit(db: Any, t: Trade) -> tuple[list[str], float | None]:
    r = db.one("SELECT reasons, details FROM decisions WHERE mode='simulation' AND market=? AND action='vendre' AND "
               "ts BETWEEN ? AND ? ORDER BY ts DESC LIMIT 1", (t.market, t.exit_ts - 20 * 60_000, t.exit_ts + 1_000))
    if r is None:
        return [], None
    try:
        reasons = json.loads(r["reasons"] or "[]")
    except ValueError:
        reasons = []
    return [str(x) for x in reasons][:3], None


def classify(t: Trade, dec: dict[str, Any] | None, exit_reasons: list[str], stop: float | None) -> dict[str, Any]:
    ret = t.net_ret
    mean = sd = rt = None
    if dec:
        try:
            mean = float(dec["esperance_nette"])
            sd = float(dec["ecart_type"])
            rt = float(dec["cout_aller_retour"]) if dec.get("cout_aller_retour") is not None else None
        except (KeyError, TypeError, ValueError):
            mean = sd = None
    z = (ret - mean) / sd if mean is not None and sd and sd > 0 else None
    fee_frac = t.fees_eur / t.cost_eur if t.cost_eur > 0 else 0.0
    gross_ret = t.gross_pnl_eur / t.cost_eur if t.cost_eur > 0 else 0.0
    exit_px = t.proceeds_eur / t.qty if t.qty > 0 else None
    if ret > 0:
        cat = CHANCE if z is not None and z > 2 else REUSSITE
    elif z is None:
        cat = INCONNUE
    elif z >= -2:
        cat = NORMALE
    elif rt is not None and fee_frac > 1.5 * rt and gross_ret > -rt:
        cat = EXECUTION
    elif stop and exit_px and any("stop" in r for r in exit_reasons) and exit_px < 0.98 * stop:
        cat = GAP
    else:
        cat = HYPOTHESE
    return {"marche": t.market, "strategie": t.strategy, "entree_ms": t.entry_ts, "sortie_ms": t.exit_ts,
            "resultat_net_eur": round(t.net_pnl_eur, 4), "rendement_net": round(ret, 6),
            "esperance_annoncee": None if mean is None else round(mean, 6),
            "ecart_type_annonce": None if sd is None else round(sd, 6), "z": None if z is None else round(z, 2),
            "frais_part": round(fee_frac, 6), "raisons_sortie": exit_reasons,
            "categorie": cat, "libelle": LIBELLES[cat], "erreur": cat in ERREURS}


def proba_serie(n: int, q: float, longueur: int) -> float:
    """Probabilité d'observer AU MOINS une série de `longueur` pertes consécutives en `n` transactions indépendantes de
    probabilité de perte `q` (calcul exact par récurrence sur la longueur de la série en cours)."""
    if longueur <= 0:
        return 1.0
    if n < longueur or q <= 0:
        return 0.0
    if q >= 1:
        return 1.0
    etat = [1.0] + [0.0] * (longueur - 1)       # probabilité d'une série en cours de k pertes, sans série complète
    atteint = 0.0
    for _ in range(n):
        nouveau = [0.0] * longueur
        for k, pk in enumerate(etat):
            if pk == 0.0:
                continue
            nouveau[0] += pk * (1 - q)
            if k + 1 == longueur:
                atteint += pk * q
            else:
                nouveau[k + 1] += pk * q
        etat = nouveau
    return min(1.0, atteint)


SEUIL_T, SEUIL_SERIE, MIN_REEVAL = 2.0, 0.05, 10


def reevaluation(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """PATCH 23 — réévaluation STATISTIQUE par stratégie sur l'ensemble des transactions terminées : rentabilité nette,
    gain moyen, perte moyenne, frais, fréquence des gains, espérance réalisée et son incertitude, comparaison à
    l'espérance annoncée à l'achat, et plus longue série de pertes (probabilité si les transactions étaient
    indépendantes). Une suite de « pertes normales » prises une à une peut cacher une espérance négative : seul ce
    constat agrégé le montre. AUCUNE stratégie n'est modifiée : « réévaluation recommandée » est un signalement pour
    le propriétaire et le laboratoire, à valider avant toute modification."""
    import math

    par: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in rows:
        par[r["strategie"]].append(r)
    out = []
    for s, rs in sorted(par.items(), key=lambda kv: -len(kv[1])):
        rs = sorted(rs, key=lambda r: r["sortie_ms"])
        x = [float(r["rendement_net"]) for r in rs]
        n = len(x)
        gains = [v for v in x if v > 0]
        pertes = [v for v in x if v <= 0]
        moy = sum(x) / n
        sd = math.sqrt(sum((v - moy) ** 2 for v in x) / (n - 1)) if n > 1 else None
        se = sd / math.sqrt(n) if sd else None
        t = moy / se if se else None
        annonces = [float(r["esperance_annoncee"]) for r in rs if r.get("esperance_annoncee") is not None]
        annonce = sum(annonces) / len(annonces) if annonces else None
        z_annonce = (moy - annonce) / se if se and annonce is not None else None
        serie = cours = 0
        for v in x:
            cours = cours + 1 if v <= 0 else 0
            serie = max(serie, cours)
        q = len(pertes) / n
        p_serie = proba_serie(n, q, serie) if serie else None
        motifs = []
        if n >= MIN_REEVAL and t is not None and moy < 0 and t <= -SEUIL_T:
            motifs.append(f"espérance nette réalisée négative et significative ({100 * moy:+.3f} % par transaction, "
                          f"t = {t:.2f})")
        if n >= MIN_REEVAL and z_annonce is not None and z_annonce <= -SEUIL_T:
            motifs.append(f"résultats inférieurs à l'espérance annoncée à l'achat (écart de {z_annonce:.2f} erreurs "
                          "types)")
        if n >= MIN_REEVAL and p_serie is not None and p_serie < SEUIL_SERIE and serie >= 4:
            motifs.append(f"série de {serie} pertes consécutives (probabilité {100 * p_serie:.1f} % si les "
                          "transactions étaient indépendantes)")
        out.append({
            "strategie": s, "n": n, "frequence_gains": round(len(gains) / n, 4),
            "gain_moyen": round(sum(gains) / len(gains), 6) if gains else None,
            "perte_moyenne": round(sum(pertes) / len(pertes), 6) if pertes else None,
            "esperance_realisee": round(moy, 6), "erreur_type": None if se is None else round(se, 6),
            "t": None if t is None else round(t, 2),
            "resultat_net_eur": round(sum(float(r["resultat_net_eur"]) for r in rs), 4),
            "frais_part_moyenne": round(sum(float(r["frais_part"]) for r in rs) / n, 6),
            "esperance_annoncee_moyenne": None if annonce is None else round(annonce, 6),
            "ecart_a_l_annonce_z": None if z_annonce is None else round(z_annonce, 2),
            "plus_longue_serie_pertes": serie, "proba_serie_si_independantes": None if p_serie is None
            else round(p_serie, 4),
            "pertes_normales": sum(1 for r in rs if r["categorie"] == NORMALE),
            "reevaluation_recommandee": bool(motifs), "motifs": motifs,
            "statut": ("réévaluation recommandée (aucune modification automatique)" if motifs else
                       "échantillon insuffisant" if n < MIN_REEVAL else "aucun signal statistique défavorable")})
    return {"par_strategie": out, "seuils": {"t": SEUIL_T, "proba_serie": SEUIL_SERIE, "n_min": MIN_REEVAL},
            "note": ("Constats statistiques sur toutes les transactions terminées. Aucune stratégie active n'est modifiée "
                     "automatiquement : une modification exige la validation du propriétaire et une confirmation hors "
                     "échantillon au laboratoire.")}


def analyse(db: Any, trades: list[Trade], limit: int = 200) -> dict[str, Any]:
    rows = []
    # PATCH 23 : TOUTES les transactions sont classées (la réévaluation statistique en a besoin) ; seules les
    # `limit` dernières sont détaillées dans les catégories et la liste publiée, comme avant
    for t in trades:
        dec = _decision(db, t)
        reasons, _ = _exit(db, t)
        stop = None
        if dec and dec.get("stop") is not None:
            try:
                stop = float(dec["stop"])
            except (TypeError, ValueError):
                stop = None
        rows.append(classify(t, dec, reasons, stop))
    reeval = reevaluation(rows)
    rows = rows[-limit:]
    par: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for r in rows:
        par[r["strategie"]][r["categorie"]] += 1
        par[r["strategie"]]["total"] += 1
    lecons: list[str] = []
    for s, c in sorted(par.items()):
        n = c["total"]
        err = sum(c[k] for k in ERREURS)
        if c[NORMALE]:
            lecons.append(f"{s} : {c[NORMALE]} perte(s) sur {n} restent dans la dispersion annoncée — ce ne sont pas "
                          "des erreurs, la stratégie les prévoit.")
        if c[HYPOTHESE] >= 2 and c[HYPOTHESE] / n >= 0.25:
            lecons.append(f"{s} : {c[HYPOTHESE]} perte(s) anormale(s) sur {n} — le marché s'écarte de l'historique de "
                          "cette stratégie ; à surveiller par le laboratoire (aucune modification automatique).")
        if c[EXECUTION]:
            lecons.append(f"{s} : {c[EXECUTION]} transaction(s) pénalisée(s) par des frais ou un glissement supérieurs à "
                          "l'estimation.")
        if c[GAP]:
            lecons.append(f"{s} : {c[GAP]} vente(s) au stop nettement sous le niveau prévu (trou de cotation).")
        if n >= 5 and err == 0:
            lecons.append(f"{s} : aucune erreur identifiée sur {n} transaction(s).")
    for r in reeval["par_strategie"]:
        if r["reevaluation_recommandee"]:
            lecons.append(f"{r['strategie']} : réévaluation statistique recommandée — " + " ; ".join(r["motifs"])
                          + f". Dont {r['pertes_normales']} perte(s) classée(s) « normales » une à une : prises "
                          "ensemble, elles ne le sont plus. Aucune modification automatique.")
    if not rows:
        lecons.append("Aucune transaction terminée : rien à analyser pour l'instant.")
    total = len(rows)
    return {"transactions": rows[-50:][::-1], "n": total,
            "par_categorie": {k: sum(1 for r in rows if r["categorie"] == k) for k in LIBELLES},
            "libelles": LIBELLES, "par_strategie": {s: dict(c) for s, c in par.items()}, "lecons": lecons,
            "reevaluation": reeval,
            "methode": "comparaison du résultat net à l'espérance et à la dispersion annoncées lors de l'achat "
                       "(z = (résultat − espérance) / écart-type) ; perte normale si z ≥ −2"}

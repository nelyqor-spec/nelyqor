"""PATCH 15 — thèse d'investissement : comparaison prévision / résultat après clôture, apprentissage DURABLE.

La thèse est enregistrée AVANT l'achat (decision.py) ; ce module la compare au résultat réel d'une position CLÔTURÉE.
Le bilan agrégé (calibration des scénarios, erreur moyenne, durée) est une INFORMATION : il ne modifie jamais une
stratégie, un seuil ou un profil. Toute modification passe par une validation indépendante du laboratoire et
l'autorisation du propriétaire.
"""
from __future__ import annotations

from typing import Any

FENETRE_MS = 15 * 60_000     # la thèse précède l'exécution de quelques secondes à quelques minutes


def trouver(theses: dict[str, Any], marche: str, ouverture_ms: int | None,
            intent_id: str | None = None) -> dict[str, Any] | None:
    """PATCH 15 (contre-expertise) : rattachement EXACT par l'intention d'achat qui a produit l'exécution confirmée ;
    à défaut (thèses antérieures), proximité temporelle sur le même marché, signalée comme telle."""
    if not isinstance(theses, dict):
        return None
    if intent_id:
        for t in theses.values():
            if isinstance(t, dict) and t.get("intent_id") == intent_id:
                return {**t, "rattachement": "exécution confirmée de l'ordre de cette thèse"}
    if not ouverture_ms:
        return None
    cands = [(abs(ouverture_ms - int(t.get("ts") or 0)), t) for k, t in theses.items()
             if isinstance(t, dict) and k.split("|")[0] == marche and t.get("ts")
             and -60_000 <= ouverture_ms - int(t["ts"]) <= FENETRE_MS]
    if not cands:
        return None
    t = min(cands, key=lambda x: x[0])[1]
    if t.get("intent_id") and intent_id and t["intent_id"] != intent_id:
        return None                    # thèse d'un AUTRE ordre (non exécuté, annulé) : jamais attribuée à tort
    return {**t, "rattachement": "proximité temporelle (thèse antérieure au rattachement par ordre)"}


def comparer(these: dict[str, Any], rendement: float | None, duree_ms: int | None) -> dict[str, Any]:
    """Résultat RÉEL (rendement net, frais compris) face à la prévision. Aucun jugement si une donnée manque."""
    out: dict[str, Any] = {"prevision": {k: these.get(k) for k in ("esperance_nette", "scenario_defavorable",
                                                                    "scenario_median", "scenario_favorable",
                                                                    "duree_estimee_h", "objectif_prix",
                                                                    "invalidation_prix", "horizon", "statut")},
                           "rattachement": these.get("rattachement")}
    if rendement is None:
        out["note"] = "résultat non calculable (historique incomplet) : aucune comparaison"
        return out
    q10, q90 = these.get("scenario_defavorable"), these.get("scenario_favorable")
    esp = these.get("esperance_nette")
    out["resultat"] = {"rendement_net": rendement, "duree_h": None if duree_ms is None else duree_ms / 3_600_000}
    out["ecart_a_l_esperance"] = None if esp is None else rendement - float(esp)
    out["dans_l_intervalle_10_90"] = (None if q10 is None or q90 is None else float(q10) <= rendement <= float(q90))
    d = these.get("duree_estimee_h")
    out["ecart_duree_h"] = None if d is None or duree_ms is None else duree_ms / 3_600_000 - float(d)
    out["lecture"] = ("conforme à la fourchette prévue" if out["dans_l_intervalle_10_90"] else
                      "hors de la fourchette prévue (10 %–90 %)" if out["dans_l_intervalle_10_90"] is False else
                      "fourchette non disponible")
    return out


def bilan(comparaisons: list[dict[str, Any]]) -> dict[str, Any]:
    """Calibration des thèses : si les scénarios étaient bien estimés, ≈ 80 % des résultats tomberaient entre le
    scénario défavorable (10 %) et favorable (90 %). Moins de 20 thèses clôturées : aucune conclusion."""
    ok = [c for c in comparaisons if c.get("resultat")]
    dedans = [c["dans_l_intervalle_10_90"] for c in ok if c.get("dans_l_intervalle_10_90") is not None]
    ecarts = [c["ecart_a_l_esperance"] for c in ok if c.get("ecart_a_l_esperance") is not None]
    res: dict[str, Any] = {"theses_cloturees": len(ok), "part_dans_l_intervalle": (sum(dedans) / len(dedans)) if dedans else None,
                           "ecart_moyen_a_l_esperance": (sum(ecarts) / len(ecarts)) if ecarts else None,
                           "attendu": 0.80}
    if len(ok) < 20:
        res["conclusion"] = f"{len(ok)} thèse(s) clôturée(s) : trop peu pour juger la calibration (≥ 20 requises)."
    elif res["part_dans_l_intervalle"] is not None and res["part_dans_l_intervalle"] < 0.65:
        res["conclusion"] = ("prévisions TROP OPTIMISTES ou trop étroites : résultats souvent hors fourchette. "
                             "Information transmise au laboratoire ; aucune stratégie n'est modifiée automatiquement.")
    elif res["ecart_moyen_a_l_esperance"] is not None and res["ecart_moyen_a_l_esperance"] < 0:
        res["conclusion"] = ("résultats en moyenne INFÉRIEURS à l'espérance annoncée. Information transmise au "
                             "laboratoire ; aucune stratégie n'est modifiée automatiquement.")
    else:
        res["conclusion"] = "calibration compatible avec les prévisions (à confirmer dans la durée)."
    return res

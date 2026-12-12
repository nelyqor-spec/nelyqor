"""PATCH 30 — SÉCURISATION DYNAMIQUE DES BÉNÉFICES (stop suiveur intelligent, jamais abaissé).

Constat de l'audit (PATCH 30, § 1) : dans le moteur principal, le stop d'une position était fixé À L'ACHAT
(``position_meta.stop``, ≈ 2,5 ATR sous l'entrée) puis n'était JAMAIS relevé quand la position gagnait. Les seules
sorties étaient : stop initial, invalidation de la thèse (clôture de bougie), durée maximale. Une position montée à
+6 % pouvait donc redescendre jusqu'à son stop initial, sous le prix d'achat, tout en étant affichée « protégée »
(protégée contre une perte plus grande, pas sécurisée). Les sorties dynamiques du PATCH 14 restaient en observation.

Ce module calcule un SEUIL DE PROTECTION DES GAINS, pur et testable sans réseau :

- l'objectif n'est plus une vente : le gain au sommet franchissant ``activation`` ACTIVE la sécurisation ;
- le plus haut prix vendable (meilleure offre d'achat) depuis l'achat est mémorisé, avec le gain maximal brut et net ;
- le seuil remonte avec le sommet et n'est JAMAIS abaissé sur une même position (quantité inchangée ou réduite) ;
- la distance au sommet s'adapte à la volatilité (σ des bougies 5 min), au spread et au glissement, bornée ;
- une fois actif, le seuil couvre au minimum les frais d'achat et de vente et le glissement (sortie à l'équilibre net) ;
- le seuil reste toujours au moins ``marge_prix`` sous le prix vendable : jamais une vente déguisée ;
- les protections contre les pertes existantes sont conservées : le stop effectif = max(stop initial, seuil).

Le seuil est un NIVEAU DE DÉCLENCHEMENT, pas un prix d'exécution garanti : un stop déclenché devient un ordre au
marché (glissement, gaps, suspension de marché).

Méthodes comparées par ``scripts/etude_patch30_sorties.py`` (mêmes entrées, frais, données Bitvavo réelles) :
``fixe`` (écart constant), ``proportionnel`` (part du gain maximal conservée), ``volatilite`` (k·σ),
``paliers`` (tableau du propriétaire : sommet +2 % → +1 %, +6 % → +5 %, …) et ``hybride`` (paliers, mais distance
au moins égale au bruit mesuré : volatilité, spread, glissement).
"""
from __future__ import annotations

import math
from dataclasses import asdict, dataclass, replace
from typing import Any

METHODES = ("fixe", "proportionnel", "volatilite", "paliers", "hybride")
HISTORIQUE_MAX = 60


@dataclass(frozen=True)
class Regles:
    # défaut = politique RETENUE par l'étude PATCH 30 (critère pré-enregistré : meilleur rendement net moyen en
    # calibration, données réelles Bitvavo 1 min, 24 marchés, 60 jours) — confirmée hors échantillon sur les entrées
    # de cassure (−1,08 % contre −1,72 % pour l'ancien stop fixe) ; voir docs/PATCH30_RAPPORT.md § 4
    methode: str = "volatilite"
    activation: float = 0.01         # gain BRUT au sommet (pic / entrée − 1) qui active la sécurisation
    ecart_fixe: float = 0.01         # « fixe » : 1 % sous le sommet
    part_gardee: float = 0.6         # « proportionnel » : 60 % du gain maximal conservés
    k_vol: float = 3.0               # « volatilite » / « hybride » : distance ≥ k × σ (bougies 5 min)
    pas_palier: float = 0.01         # « paliers » / « hybride » : 1 point de pourcentage
    ecart_min: float = 0.006         # distance minimale au sommet (0,6 %)
    ecart_max: float = 0.05          # distance maximale au sommet (5 %)
    frais: float = 0.0025            # frais preneur par ordre
    glissement: float = 0.001        # glissement supposé par ordre
    marge_prix: float = 0.003        # le seuil reste ≥ 0,3 % sous le prix vendable (cf. protection.MARGE_DECLENCHEUR)
    pas_relevement: float = 0.001    # relèvement d'au moins 0,1 % (pas de modification d'ordre à chaque centime)

    def valider(self) -> Regles:
        if self.methode not in METHODES:
            raise ValueError(f"méthode inconnue : {self.methode}")
        if not (0 < self.activation < 1 and 0 < self.ecart_min <= self.ecart_max < 1 and 0 < self.part_gardee < 1):
            raise ValueError("paramètres de sécurisation hors bornes")
        return self


def gain_net(prix: float, cout_unitaire: float, r: Regles) -> float:
    """Résultat NET d'une vente au prix ``prix`` : frais de vente et glissement déduits. ``cout_unitaire`` est le coût
    moyen comptable, frais d'achat COMPRIS (``Ledger.Position.avg_cost``) : ils ne sont donc pas déduits deux fois."""
    if cout_unitaire <= 0:
        return 0.0
    return prix * (1 - r.glissement) * (1 - r.frais) / cout_unitaire - 1


def prix_equilibre(cout_unitaire: float, r: Regles) -> float:
    """Prix de déclenchement dont la vente (frais et glissement déduits) rend exactement le coût d'achat."""
    return cout_unitaire / ((1 - r.glissement) * (1 - r.frais))


def distance(r: Regles, gain_pic: float, sigma: float | None, spread: float | None) -> float:
    """Distance relative entre le sommet et le seuil, selon la méthode (bornée, jamais sous le bruit d'exécution)."""
    bruit = (spread or 0.0) + r.glissement
    s = sigma if sigma is not None and math.isfinite(sigma) and sigma > 0 else None
    if r.methode == "fixe":
        d = r.ecart_fixe
    elif r.methode == "proportionnel":
        d = (1 - r.part_gardee) * gain_pic / (1 + gain_pic)
    elif r.methode == "volatilite":
        d = r.k_vol * s if s is not None else r.ecart_fixe
    elif r.methode == "paliers":
        palier = math.floor(gain_pic / r.pas_palier + 1e-9) * r.pas_palier
        protege = palier - r.pas_palier
        d = 1 - (1 + protege) / (1 + gain_pic)
    else:  # hybride : paliers, élargis si le marché est plus agité que le pas, jamais sous le bruit
        palier = math.floor(gain_pic / r.pas_palier + 1e-9) * r.pas_palier
        d_pal = 1 - (1 + palier - r.pas_palier) / (1 + gain_pic)
        d = max(d_pal, r.k_vol * s) if s is not None else d_pal
    return min(r.ecart_max, max(r.ecart_min, bruit, d))


def etat_initial(entree: float, stop_initial: float, now_ms: int, r: Regles) -> dict[str, Any]:
    return {"version": 1, "methode": r.methode, "activation": r.activation, "entree": entree,
            "stop_initial": stop_initial, "pic": entree, "pic_ms": now_ms, "creux": entree, "creux_ms": now_ms,
            "gain_max_brut": 0.0, "gain_max_net": gain_net(entree, entree, r), "baisse_max": 0.0,
            "seuil": None, "active": False, "active_ms": None, "maj_ms": now_ms, "historique": []}


def mettre_a_jour(etat: dict[str, Any] | None, *, entree: float, stop_initial: float, prix: float, now_ms: int,
                  r: Regles, sigma: float | None = None, spread: float | None = None,
                  cout_unitaire: float | None = None) -> tuple[dict[str, Any], float | None, list[str]]:
    """Met à jour l'état avec le dernier prix VENDABLE (meilleure offre d'achat). Renvoie (état, seuil, raisons).

    - ``entree`` : prix moyen d'entrée (coût unitaire frais d'achat compris si ``cout_unitaire`` est absent) ;
    - le seuil renvoyé est None tant que la sécurisation n'est pas active ;
    - un prix non positif ou non fini ne modifie RIEN (donnée invalide, jamais de décision dessus)."""
    r.valider()
    cout = cout_unitaire if cout_unitaire and cout_unitaire > 0 else entree
    e = dict(etat) if etat else etat_initial(entree, stop_initial, now_ms, r)
    raisons: list[str] = []
    if not (isinstance(prix, (int, float)) and math.isfinite(prix) and prix > 0) or entree <= 0:
        return e, e.get("seuil"), ["prix invalide : état inchangé"]
    if abs(float(e.get("entree") or 0) - entree) > entree * 1e-9:
        # renfort (prix moyen modifié) : nouvelle position au sens de la protection, MAIS le seuil acquis n'est
        # jamais abaissé s'il reste sous le prix (règle conservatrice) ; le sommet repart du prix moyen
        ancien = e.get("seuil")
        e = etat_initial(entree, stop_initial, now_ms, r)
        if ancien and ancien < prix * (1 - r.marge_prix):
            e["seuil"], e["active"], e["active_ms"] = float(ancien), True, now_ms
        raisons.append("prix moyen modifié : suivi réinitialisé (seuil acquis conservé)")
    if prix > e["pic"]:
        e["pic"], e["pic_ms"] = prix, now_ms
    if prix < e["creux"]:
        e["creux"], e["creux_ms"] = prix, now_ms
    gain_pic = e["pic"] / entree - 1
    e["gain_max_brut"] = max(float(e["gain_max_brut"]), gain_pic)
    e["gain_max_net"] = max(float(e["gain_max_net"]), gain_net(e["pic"], cout, r))
    e["baisse_max"] = min(float(e.get("baisse_max", 0.0)), prix / entree - 1)
    e["maj_ms"] = now_ms
    if not e["active"] and gain_pic >= r.activation:
        e["active"], e["active_ms"] = True, now_ms
        raisons.append(f"sécurisation activée : sommet +{gain_pic:.2%} ≥ seuil d'activation +{r.activation:.2%}")
    if not e["active"]:
        return e, e.get("seuil"), raisons or ["sécurisation pas encore activée"]
    d = distance(r, gain_pic, sigma, spread)
    voulu = max(e["pic"] * (1 - d), prix_equilibre(cout, r))     # au minimum : frais et glissement couverts
    plafond = prix * (1 - r.marge_prix)                              # jamais au-dessus du prix vendable
    voulu = min(voulu, plafond)
    ancien = e.get("seuil")
    if ancien is None:
        if voulu > stop_initial:
            e["seuil"] = voulu
            raisons.append(f"seuil posé à {voulu:.10g} (sommet {e['pic']:.10g}, distance {d:.2%})")
    elif voulu >= ancien * (1 + r.pas_relevement):
        e["seuil"] = voulu
        raisons.append(f"seuil relevé {ancien:.10g} → {voulu:.10g} (sommet {e['pic']:.10g}, distance {d:.2%})")
    if e.get("seuil") is not None and (ancien is None or e["seuil"] != ancien):
        e["historique"] = (list(e.get("historique") or []) + [{"ts": now_ms, "seuil": e["seuil"], "pic": e["pic"],
                                                               "gain_max_brut": round(e["gain_max_brut"], 6)}])[-HISTORIQUE_MAX:]
    return e, e.get("seuil"), raisons or ["seuil inchangé (jamais abaissé)"]


def stop_effectif(stop_initial: float, seuil: float | None) -> float:
    """Le stop posé chez l'échange : protection contre les pertes ET sécurisation, la plus haute des deux."""
    return max(stop_initial, seuil or 0.0)


def resume(etat: dict[str, Any] | None, prix: float | None, cout_unitaire: float, r: Regles,
           stop_actif: float | None = None) -> dict[str, Any]:
    """Champs affichés sur la fiche d'une position (tous dérivés de l'état enregistré ; aucun prix inventé)."""
    if not etat:
        return {"disponible": False, "note": "suivi de sécurisation pas encore enregistré pour cette position"}
    seuil = etat.get("seuil")
    pic = float(etat["pic"])
    out = {"disponible": True, "methode": etat.get("methode"), "active": bool(etat.get("active")),
           "activation": etat.get("activation"), "pic": pic, "pic_ms": etat.get("pic_ms"),
           "gain_max_brut": etat.get("gain_max_brut"), "gain_max_net": etat.get("gain_max_net"),
           "baisse_max": etat.get("baisse_max"), "seuil": seuil, "stop_initial": etat.get("stop_initial"),
           "historique": list(etat.get("historique") or [])[-20:]}
    if prix and prix > 0:
        g_act = gain_net(prix, cout_unitaire, r)
        out["gain_actuel_net"] = g_act
        out["abandonne_depuis_sommet"] = max(0.0, float(etat.get("gain_max_net", 0.0)) - g_act)
    niveau = stop_actif if stop_actif else stop_effectif(float(etat.get("stop_initial") or 0), seuil)
    if niveau:
        g_pro = gain_net(niveau, cout_unitaire, r)   # THÉORIQUE : exécution au déclencheur
        out["gain_protege_net"] = g_pro
        out["type_protection"] = ("sécurisation des gains" if g_pro > 0 else
                                  "limitation des pertes")
    out["note"] = ("seuil de déclenchement, pas un prix d'exécution garanti (glissement, gaps, suspension possibles)")
    return out


def regles_depuis(cfg: dict[str, Any] | None) -> Regles:
    base = Regles()
    if not cfg:
        return base
    champs = {k: type(getattr(base, k))(v) for k, v in cfg.items() if hasattr(base, k)}
    return replace(base, **champs).valider()


def en_dict(r: Regles) -> dict[str, Any]:
    return asdict(r)

"""PATCH 14 final — trading adaptatif EN DIRECT, en OBSERVATION (aucun ordre ; portefeuilles virtuels 100 € et 500 €).

Réutilise exactement les règles de backend/strategies/adaptative.py (régime, configurations, apprentissage, coûts,
sorties dynamiques). À chaque minute clôturée : régime et configurations par marché ; chaque signal est suivi
virtuellement (apprentissage) ; un achat virtuel n'a lieu que si l'espérance nette apprise est positive. Chaque seconde :
les positions virtuelles sont réévaluées sur la photo à la seconde (pression, carnet, élan…). Données absentes ou
périmées (> 10 s) : aucune décision, marché signalé « données insuffisantes ».
"""
from __future__ import annotations

import logging
import math
from dataclasses import dataclass, field
from typing import Any

import numpy as np

from ..execution.sortie_dynamique import Mesures, SuiviDynamique
from .adaptative import (
    DUREE_MAX_MIN,
    FRAIS_TAKER,
    GLISS_BASE,
    STAGNATION_MIN,
    Apprentissage,
    PortefeuilleVirtuel,
    caracteristiques,
    configurations,
    couts,
    mesures_minute,
    regime,
)

log = logging.getLogger(__name__)

MIN_MS = 60_000
MINUTES_REQUISES = 300
FENETRE_RACHAT_MS = 4 * 3_600_000


def score_selection(volume_24h_eur: float, spread_rel: float | None, sigma_min: float | None, minutes: int) -> float | None:
    """Intérêt d'un marché ÉTABLI pour le court terme : liquidité, spread faible, mouvement exploitable face aux coûts,
    historique suffisant. None si les données manquent (marché signalé, jamais supposé intéressant)."""
    if spread_rel is None or sigma_min is None or minutes < MINUTES_REQUISES or volume_24h_eur <= 0:
        return None
    cout = couts(spread_rel, 50.0, volume_24h_eur / 1440)["total"]
    mouvement = sigma_min * math.sqrt(60)                      # amplitude typique sur une heure
    return round(math.log10(volume_24h_eur) + 2 * min(mouvement / max(cout, 1e-6), 3) - 200 * spread_rel, 3)


@dataclass
class ObservateurAdaptatif:
    journal: Any
    apprentissage: Apprentissage = field(default_factory=Apprentissage)
    portefeuilles: dict[str, PortefeuilleVirtuel] = field(
        default_factory=lambda: {"100": PortefeuilleVirtuel(100.0), "500": PortefeuilleVirtuel(500.0)})
    virtuels: list[dict[str, Any]] = field(default_factory=list)     # signaux suivis pour l'apprentissage
    suivis: dict[tuple[str, str], SuiviDynamique] = field(default_factory=dict)
    derniere_minute: dict[str, int] = field(default_factory=dict)
    marches: dict[str, dict[str, Any]] = field(default_factory=dict)  # dernier diagnostic par marché
    ventes: dict[tuple[str, str], int] = field(default_factory=dict)  # (portefeuille, marché) -> instant de la vente
    # PATCH 14 (accueil) — AFFICHAGE seulement : valeur RÉELLE de chaque portefeuille virtuel relevée une fois par
    # minute (espèces + positions au dernier bid frais). Aucun point interpolé : si un cours manque ou est périmé,
    # la minute n'est pas enregistrée. Rien ici n'intervient dans les décisions.
    debut_ms: dict[str, int | None] = field(default_factory=dict)       # démarrage du portefeuille
    debut_note: dict[str, str] = field(default_factory=dict)
    courbes: dict[str, dict[str, list[list[float]]]] = field(default_factory=dict)  # {"min", "h", "j"} -> [t, valeur]
    valo: dict[str, dict[str, Any]] = field(default_factory=dict)        # dernière valorisation complète
    derniere_valo: int = 0
    version_courbes: int = 0

    # ---------------------------------------------------------------- chaque seconde
    def seconde(self, now: int, etats: dict[str, Any], photos: dict[str, dict[str, Any]],
                volumes_24h: dict[str, float] | None = None) -> None:
        minute = now // MIN_MS * MIN_MS
        for mk, e in etats.items():
            if self.derniere_minute.get(mk) != minute:
                self.derniere_minute[mk] = minute
                self._minute(mk, e, minute, photos.get(mk), (volumes_24h or {}).get(mk, 0.0), now)
        self._gerer(now, photos)
        if self.derniere_valo != minute:
            self.derniere_valo = minute
            try:
                self._valoriser(now, photos)
            except Exception:  # noqa: BLE001 — l'affichage ne perturbe jamais l'observation : erreur journalisée
                log.exception("relevé de valeur des portefeuilles virtuels impossible (affichage seulement)")

    # ---------------------------------------------------------------- PATCH 14 (accueil) : affichage seulement
    def _valoriser(self, now: int, photos: dict[str, dict[str, Any]]) -> None:
        for nom, pf in self.portefeuilles.items():
            if self.debut_ms.get(nom) is None:
                ts = [int(q["t"]) for q in pf.positions.values() if q.get("t")] + [int(r["t_achat"]) for r in pf.journal if r.get("t_achat")]
                if ts:
                    self.debut_ms[nom], self.debut_note[nom] = min(ts), "première opération enregistrée"
                else:
                    self.debut_ms[nom], self.debut_note[nom] = now, "démarrage enregistré"
            prix: dict[str, float] = {}
            for mk in pf.positions:
                p = photos.get(mk)
                if p is None or p.get("bid") is None or now - int(p.get("ts") or 0) > 10_000:
                    break                                  # cours absent ou périmé : aucune valeur inventée
                prix[mk] = float(p["bid"])
            else:
                v = round(pf.valeur(prix), 4)
                self.valo[nom] = {"t": now, "v": v, "prix": prix}
                c = self.courbes.setdefault(nom, {"min": [], "h": [], "j": []})
                c["min"] = [x for x in c["min"] if x[0] >= now - 25 * 3_600_000] + [[now, v]]
                for cle, pas, cap in (("h", 3_600_000, 24 * 95), ("j", 86_400_000, 3660)):
                    lst = c[cle]
                    if lst and lst[-1][0] // pas == now // pas:
                        lst[-1] = [now, v]                 # dernier point RÉEL de l'intervalle
                    else:
                        lst.append([now, v])
                    del lst[:-cap]
                self.version_courbes += 1

    def courbes_etat(self) -> dict[str, Any]:
        return {"version": self.version_courbes, "courbes": self.courbes,
                "debut_ms": self.debut_ms, "debut_note": self.debut_note}

    def _minute(self, mk: str, e: Any, minute: int, photo: dict[str, Any] | None, vol24: float, now: int) -> None:
        mins = [b for b in e.minutes if b.t < minute][-1440:]               # minutes CLÔTURÉES uniquement
        diag: dict[str, Any] = {"minutes": len(mins), "maj_ms": now}
        if len(mins) < MINUTES_REQUISES or photo is None:
            diag.update(statut="données insuffisantes",
                        raison=f"{len(mins)} minutes d'historique (< {MINUTES_REQUISES})" if len(mins) < MINUTES_REQUISES
                        else "aucune donnée à la seconde valide")
            self.marches[mk] = diag
            return
        a = np.array([[b.o, b.h, b.b, b.c, b.v] for b in mins], dtype=float)
        o, h, lo, c, v = a.T
        f = caracteristiques(o, h, lo, c, v)
        i = len(c) - 1
        reg = regime(f, i, c[i])
        spread = float(photo["spread_bps"]) / 1e4 if photo.get("spread_bps") is not None else None
        vm = float(f["vol_min_eur"][i]) if f["vol_min_eur"][i] == f["vol_min_eur"][i] else 0.0
        cout = couts(spread or 0.0, 50.0, vm)
        co = cout["par_ordre"]
        self._apprendre(mk, o[i], h[i], lo[i], c[i], f, i, co)
        cfgs = configurations(f, i, o[i], h[i], lo[i], c[i], reg)
        sigma = float(f["sigma"][i]) if f["sigma"][i] == f["sigma"][i] else None
        diag.update(statut="analysé", regime=reg, configurations=cfgs, cout_aller_retour=round(cout["total"], 5),
                    score_selection=score_selection(vol24, spread, sigma, len(mins)))
        for cfg in cfgs:                                   # apprentissage : chaque signal est suivi virtuellement
            if not any(x["marche"] == mk and x["configuration"] == cfg for x in self.virtuels):
                self.virtuels.append({"marche": mk, "configuration": cfg, "cle": f"{cfg}|{reg}", "t": now, "entree": None,
                                      "suivi": None, "sigma": sigma or 0.0, "co": co})
        dec, raisons, esp = "attendre", ["aucune configuration d'achat"], None
        if cfgs:
            cle = f"{cfgs[0]}|{reg}"
            esp = self.apprentissage.esperance(cle)
            dec, raisons = ("acheter", [f"{cfgs[0]} en régime {reg}", esp["raison"]]) if esp["autorise"] else \
                ("attendre", [f"{cfgs[0]} en régime {reg}", esp["raison"], "le robot reste en euros"])
            if dec == "acheter":
                self._acheter(mk, cfgs[0], reg, photo, sigma or 0.0, cout["glissement"] / 2, now, esp)
        diag.update(decision=dec, raisons=raisons, esperance=esp, statut_decision="expérimental (observation)")
        self.marches[mk] = diag

    def _apprendre(self, mk: str, o: float, h: float, lo: float, c: float, f: dict[str, np.ndarray], i: int, co: float) -> None:
        for x in [x for x in self.virtuels if x["marche"] == mk]:
            if x["entree"] is None:                          # entrée à l'ouverture de la minute suivant le signal
                x["entree"], x["n"] = o, 0
                x["suivi"] = SuiviDynamique(o, o * (1 - max(0.008, 2.5 * x["sigma"] * math.sqrt(15))))
            s: SuiviDynamique = x["suivi"]
            x["n"] += 1
            px = None
            if lo <= s.stop:
                px = min(o, s.stop)
            elif x["n"] >= STAGNATION_MIN and c / x["entree"] - 1 < x["co"]:
                px = c
            elif x["n"] >= DUREE_MAX_MIN or s.evaluer(mesures_minute(f, i, c)).action == "vendre":
                px = c
            if px is not None:
                net = px * (1 - x["co"]) / (x["entree"] * (1 + x["co"])) - 1
                self.apprentissage.ajouter(x["cle"], net, f"{mk}|{x['configuration']}|{x['t']}",
                                           {"marche": mk, "configuration": x["configuration"], "signal_ms": x["t"],
                                            "entree": x["entree"], "sortie": px, "duree_min": x["n"],
                                            "issue": "réussite" if net > 0 else "échec"})
                self.virtuels.remove(x)

    def _acheter(self, mk: str, cfg: str, reg: str, p: dict[str, Any], sigma: float, gliss: float, now: int,
                 esp: dict[str, Any]) -> None:
        for nom, pf in self.portefeuilles.items():
            dist = max(0.008, 2.5 * sigma * math.sqrt(15))
            prix = {m: q["entree"] for m, q in pf.positions.items()}
            mt = pf.montant(prix, dist)
            px = float(p["ask"]) * (1 + gliss)     # l'ask contient déjà le demi-spread : aucun double comptage
            rachat = now - self.ventes.get((nom, mk), -10**15) <= FENETRE_RACHAT_MS
            if mt and pf.acheter(mk, px, mt, FRAIS_TAKER, now, {"configuration": cfg, "regime": reg, "rachat": rachat}):
                self.suivis[(nom, mk)] = SuiviDynamique(px, px * (1 - dist))
                self.journal({"id": f"ad-{nom}-{mk}-{now}", "ts": now, "marche": mk, "origine": f"adaptatif/{nom}",
                              "statut": "decision_racheter" if rachat else "decision_acheter", "mode": "observation",
                              "score": None, "conditions": {"regime": reg, "configuration": cfg, "ask": p["ask"],
                                                            "esperance_nette": esp.get("moyenne")},
                              "raisons": [f"{cfg} en régime {reg}", esp["raison"], f"montant virtuel {mt:.2f} €"],
                              "prix_entree": px,
                              # PATCH 14.1 (traçabilité) : valeurs exactes de l'achat virtuel
                              "quantite": pf.positions[mk]["qte"], "frais_eur": mt * FRAIS_TAKER,
                              "execution": {"montant": mt, "quantite": pf.positions[mk]["qte"], "prix": px,
                                            "frais_achat": mt * FRAIS_TAKER, "taux_frais": FRAIS_TAKER, "rachat": rachat}})

    def _gerer(self, now: int, photos: dict[str, dict[str, Any]]) -> None:
        for nom, pf in self.portefeuilles.items():
            for mk, pos in list(pf.positions.items()):
                p = photos.get(mk)
                s = self.suivis.get((nom, mk))
                if p is None or s is None or now - int(p.get("ts") or now) > 10_000:
                    continue                                 # données périmées : aucune décision
                bid = float(p["bid"])
                raison = None
                if bid <= s.stop:
                    raison = "stop (protection, jamais abaissé)"
                elif now - pos["t"] >= STAGNATION_MIN * MIN_MS and bid / pos["entree"] - 1 < 0.003:
                    raison = "potentiel insuffisant (stagnation)"
                elif now - pos["t"] >= DUREE_MAX_MIN * MIN_MS:
                    raison = "durée maximale"
                else:
                    d = s.evaluer(Mesures.depuis_photo(p))
                    if d.action == "vendre":
                        raison = d.raisons[0]
                if raison:
                    r = pf.vendre(mk, bid * (1 - GLISS_BASE), FRAIS_TAKER, now, raison)   # le bid contient le demi-spread
                    self.suivis.pop((nom, mk), None)
                    if r is not None:
                        self.ventes[(nom, mk)] = now
                        self.journal({"id": f"ad-v-{nom}-{mk}-{now}", "ts": now, "marche": mk, "origine": f"adaptatif/{nom}",
                                      "statut": "decision_vendre", "mode": "observation", "score": None,
                                      "conditions": {"bid": bid}, "raisons": [raison], "prix_entree": r["entree"],
                                      "prix_sortie": bid, "resultat_eur": round(r["resultat_eur"], 4),
                                      # PATCH 14.1 (traçabilité) : valeurs exactes de la vente virtuelle
                                      "quantite": r["qte"], "frais_eur": r["frais_achat"] + r["frais_vente"],
                                      "execution": {"t_achat": r["t_achat"], "prix_achat": r["entree"], "prix_vente": r["sortie"],
                                                    "montant": r["montant"], "quantite": r["qte"], "recu": r["recu"],
                                                    "frais_achat": r["frais_achat"], "frais_vente": r["frais_vente"],
                                                    "resultat_eur": r["resultat_eur"], "taux_frais": FRAIS_TAKER,
                                                    "configuration": r.get("configuration"), "regime": r.get("regime")}})

    def etat(self) -> dict[str, Any]:
        pf = {}
        for nom, p in self.portefeuilles.items():
            j = p.journal
            gains = [x["resultat_eur"] for x in j]
            va = self.valo.get(nom) or {}
            px = va.get("prix") or {}
            pf[nom] = {"capital": p.capital, "especes": round(p.especes, 2), "positions": {m: {**{k: q.get(k) for k in ("entree", "montant", "configuration", "regime", "qte", "t")},
                                                                                               "prix": px.get(m), "valeur_eur": round(q["qte"] * px[m], 4) if m in px else None}
                                                                                           for m, q in p.positions.items()},
                       "valeur_eur": va.get("v"), "valeur_ts": va.get("t"), "investi_eur": round(sum(q["montant"] for q in p.positions.values()), 2),
                       "debut_ms": self.debut_ms.get(nom), "debut_note": self.debut_note.get(nom),
                       "operations": len(j), "gagnantes": sum(1 for g in gains if g > 0),
                       "resultat_realise_eur": round(sum(gains), 4), "frais_eur": round(p.frais_total, 4), "dernieres": j[-8:]}
        appr = {k: self.apprentissage.esperance(k) for k in sorted(self.apprentissage.resultats)}
        tri = sorted(self.marches.items(), key=lambda kv: -(kv[1].get("score_selection") or -1e9))
        return {"statut": "expérimental : observation seulement, aucun ordre, activation réservée au propriétaire",
                "portefeuilles": pf, "apprentissage": appr,
                "marches": dict(tri[:25]),
                "donnees_insuffisantes": sorted(m for m, d in self.marches.items() if d.get("statut") == "données insuffisantes")}

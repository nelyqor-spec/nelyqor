"""PATCH 14 — stratégie ÉVÉNEMENTIELLE (nouvelles cotations, annonces de cotation, afflux d'acheteurs).

Indépendante des stratégies existantes (aucune n'est modifiée), avec son PROPRE budget et sa PROPRE comptabilité, pour
mesurer ses performances sans conflit de capital ni de positions. Elle ne s'intéresse qu'aux marchés sous surveillance
renforcée (Opportunity Radar) : nouvelle cotation sur Bitvavo, annonce de cotation sur une grande plateforme pour une
crypto négociable sur Bitvavo.

Modes (jamais le réel automatiquement) :
- « observation » (DÉFAUT) : décisions complètes, exécutions VIRTUELLES au carnet réel (prix d'achat = meilleure offre +
  glissement selon la profondeur, frais 0,25 %, vente au meilleur bid − glissement) ; rien n'est acheté ;
- « simulation » : mêmes décisions, transmises au moteur qui les exécute dans le portefeuille FICTIF (Guardian, minimums,
  protections) ; activable seulement par le propriétaire ;
- « arret » : rien n'est évalué.
Le mode réel n'est PAS câblé pour cette stratégie : il exigera une validation statistique et l'autorisation explicite.

Règles (HEURISTIQUES non validées — l'étude historique et la simulation prospective les évaluent) :
- entrée : variation 60 s >= +1,5 %, accélération > 0, pression acheteuse 30 s >= 62 %, cadence des transactions >= 2×
  la normale, carnet déséquilibré côté achat, spread <= 80 pb, profondeur à 1 % >= 20× le montant, tendance 5 min non
  baissière, hausse sur 5 min <= 25 % (pas d'achat d'un mouvement déjà épuisé), et coûts estimés (frais aller-retour +
  spread + glissement) <= 1/3 de l'élan de la minute — sinon REFUS motivé (espérance nette insuffisante) ;
- montant : min(budget restant de la stratégie, 5 % du capital, profondeur / 20), refusé sous le minimum protégeable ;
- sortie : stop initial −3 %, stop suiveur depuis le plus haut (max(1,5 %, 3 × volatilité de la minute)), vente de la
  MOITIÉ à +4 % puis stop remonté au prix d'entrée + frais, sortie si la pression acheteuse s'essouffle (< 40 % avec
  variation 10 s négative), durée maximale 2 h, données absentes > 30 s : sortie prudente.
Ne cherche jamais le sommet ; ne suppose jamais une vente intégralement exécutée au prix voulu (glissement modélisé).
"""
from __future__ import annotations

import json
import math
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

FRAIS = 0.0025
MODES = ("observation", "simulation", "arret")


@dataclass
class Regles:
    var_60s_min: float = 0.015
    pression_min: float = 0.62
    afflux_min: float = 2.0
    desequilibre_min: float = 0.10
    spread_max_bps: float = 80.0
    profondeur_mult: float = 20.0
    var_5min_max: float = 0.25
    stop_initial: float = 0.03
    suiveur_min: float = 0.015
    partiel_gain: float = 0.04
    essoufflement: float = 0.40
    duree_max_ms: int = 2 * 3_600_000
    budget_part: float = 0.10       # part du capital réservée à la stratégie (isolée des autres)
    pause_apres_sortie_ms: int = 15 * 60_000  # pas de nouvelle entrée sur ce marché juste après une sortie (anti-va-et-vient)
    montant_part: float = 0.05      # part du capital par opération
    minimum_eur: float = 5.5        # minimum protégeable (minimum Bitvavo 5 € + marge, PATCH 6)


def glissement(montant: float, liquidite: float | None) -> float:
    """Glissement estimé : 0,1 % + moitié de la part de la profondeur consommée (jamais nul)."""
    if not liquidite or liquidite <= 0:
        return 0.02
    return 0.001 + 0.5 * montant / liquidite


@dataclass
class PositionEv:
    marche: str
    id: str
    entree: float
    qte: float
    cout: float          # euros dépensés, frais compris
    t: int
    pic: float
    stop: float
    partiel: bool = False
    recu: float = 0.0    # euros reçus des ventes partielles (frais déduits)
    qte_vendue_papier: float = 0.0
    notionnel_vendu_papier: float = 0.0
    frais_vente_papier: float = 0.0
    frais_achat_papier: float | None = None
    sortie_a_reconcilier: bool = False


@dataclass
class StrategieEvenementielle:
    journal: Callable[[dict[str, Any]], None]
    notifier: Callable[[str, str, str], None] | None = None
    mode: str = "observation"
    regles: Regles = field(default_factory=Regles)
    capital: float = 100.0
    surveillance: dict[str, dict[str, Any]] = field(default_factory=dict)
    positions: dict[str, PositionEv] = field(default_factory=dict)
    clos: list[dict[str, Any]] = field(default_factory=list)
    ordres: list[dict[str, Any]] = field(default_factory=list)   # mode simulation : à exécuter par le moteur
    _refus_ms: dict[str, int] = field(default_factory=dict)
    achats_en_soumission: dict[str, PositionEv] = field(default_factory=dict)
    sorties_en_soumission: set[str] = field(default_factory=set)

    # ------------------------------------------------------------------ surveillance
    def surveiller(self, marche: str, raison: str, source: str, jusqu_ms: int) -> None:
        self.surveillance[marche] = {"raison": raison, "source": source, "jusqu_ms": jusqu_ms}

    def engage(self) -> float:
        return (sum(p.cout for p in self.positions.values())
                + sum(o["projet"].cout for o in self.ordres if o["cote"] == "buy")
                + sum(p.cout for p in self.achats_en_soumission.values()))

    # ------------------------------------------------------------------ chaque seconde
    def seconde(self, photos: dict[str, dict[str, Any]], now: int) -> None:
        if self.mode == "arret":
            return
        for mk in [m for m, s in self.surveillance.items() if s["jusqu_ms"] < now and m not in self.positions]:
            self.surveillance.pop(mk)
        for mk, pos in list(self.positions.items()):
            self._gerer(pos, photos.get(mk), now)
        achats_en_attente = set(self.achats_en_soumission) | {o["marche"] for o in self.ordres if o["cote"] == "buy"}
        for mk in self.surveillance:
            if mk not in self.positions and mk not in achats_en_attente and mk in photos and \
                    now - self._refus_ms.get("sortie-" + mk, -10**15) >= self.regles.pause_apres_sortie_ms:
                self._evaluer(mk, photos[mk], now)

    def _evaluer(self, mk: str, p: dict[str, Any], now: int) -> None:
        R = self.regles
        refus: list[str] = []
        def g(k: str) -> Any:
            return p.get(k)

        def exige(cond: bool, motif: str) -> None:
            if not cond:
                refus.append(motif)
        v60 = g("var_60s")
        exige(v60 is not None and v60 >= R.var_60s_min, f"élan 60 s insuffisant ({_pct(v60)} < {_pct(R.var_60s_min)})")
        if refus and (v60 is None or v60 < R.var_60s_min / 2):
            return  # aucun mouvement notable : rien à journaliser (évite le bruit)
        exige((g("acceleration") or 0) > 0, "pas d'accélération")
        exige((g("pression_acheteuse_30s") or 0) >= R.pression_min, f"pression acheteuse {_pct(g('pression_acheteuse_30s'))}")
        exige((g("afflux_transactions") or 0) >= R.afflux_min, "pas d'afflux de transactions")
        exige((g("desequilibre_carnet") or -1) >= R.desequilibre_min, "carnet non déséquilibré à l'achat")
        exige(g("spread_bps") is not None and g("spread_bps") <= R.spread_max_bps, f"spread {g('spread_bps'):.0f} pb trop large"
              if g("spread_bps") is not None else "spread inconnu")
        exige((g("var_5min") or 0) <= R.var_5min_max, "hausse déjà épuisée (> 25 % en 5 min)")
        exige((g("tendances") or {}).get("5m") != "baissière", "tendance 5 min baissière")
        montant = min(self.capital * R.budget_part - self.engage(), self.capital * R.montant_part,
                      (g("liquidite_eur_1pct") or 0) / R.profondeur_mult)
        exige(montant >= R.minimum_eur, f"montant possible {montant:.2f} € < minimum protégeable {R.minimum_eur} €")
        couts = 2 * FRAIS + (g("spread_bps") or 0) / 1e4 + 2 * glissement(max(montant, 1), g("liquidite_eur_1pct"))
        exige(v60 is None or couts <= v60 / 3, f"coûts estimés {_pct(couts)} > 1/3 de l'élan : espérance nette insuffisante")
        cond = {k: g(k) for k in ("prix", "bid", "ask", "spread_bps", "var_10s", "var_60s", "var_5min", "acceleration",
                                  "volatilite_1s", "pression_acheteuse_30s", "afflux_transactions",
                                  "desequilibre_carnet", "liquidite_eur_1pct", "tendances")}
        if refus:
            if now - self._refus_ms.get(mk, 0) >= 600_000:  # une trace par marché toutes les 10 min au plus
                self._refus_ms[mk] = now
                self.journal({"id": uuid.uuid4().hex, "ts": now, "marche": mk, "origine": self.surveillance[mk]["raison"],
                              "statut": "non_exploitee", "mode": self.mode, "score": _score(p), "conditions": cond,
                              "raisons": refus})
            return
        px = g("ask") * (1 + glissement(montant, g("liquidite_eur_1pct")))
        qte = montant / px
        cout = montant * (1 + FRAIS)
        pos = PositionEv(mk, uuid.uuid4().hex, px, qte, cout, now, px, px * (1 - R.stop_initial))
        observation = {"id": pos.id, "ts": now, "marche": mk, "origine": self.surveillance[mk]["raison"],
                       "mode": self.mode, "score": _score(p), "conditions": cond,
                       "raisons": ["afflux d'acheteurs confirmé (élan, accélération, pression, cadence, carnet)",
                                   f"coûts estimés {_pct(couts)} <= 1/3 de l'élan"]}
        if self.mode == "simulation":
            self.ordres.append({"cote": "buy", "marche": mk, "montant_eur": round(montant, 2), "id": pos.id,
                                "projet": pos, "observation": observation})
            return
        self.positions[mk] = pos
        self.journal({**observation, "statut": "ouverte", "prix_entree": px, "quantite": qte,
                      "frais_eur": montant * FRAIS})
        self._notif("Opportunité détectée (observation)", f"{mk} : achat virtuel de {montant:.2f} €", f"ev-{pos.id}")

    def confirmer_achat_papier(self, ordre: dict[str, Any], status: str, now: int,
                               qte: float, notionnel: float, frais: float) -> PositionEv | None:
        """Un ordre papier à zéro exécution ne crée ni position, ni notification d'achat."""
        pos = ordre["projet"]
        observation = ordre["observation"]
        execution = {"statut_ordre": status, "notionnel_execute_eur": notionnel,
                     "montant_demande_eur": ordre["montant_eur"]}
        if qte <= 0:
            self.journal({**observation, "statut": "non_exploitee", "execution": execution,
                          "raisons": [*observation["raisons"], f"aucun achat confirmé dans le journal ({status})"]})
            return None
        pos.entree = pos.pic = notionnel / qte
        pos.qte, pos.cout, pos.t = qte, notionnel + frais, now
        pos.frais_achat_papier = frais
        self.positions[pos.marche] = pos
        self.journal({**observation, "statut": "ouverte", "prix_entree": pos.entree, "quantite": qte,
                      "frais_eur": frais, "execution": execution})
        self._notif("Opportunité exploitée", f"{pos.marche} : achat fictif exécuté de {notionnel:.2f} € hors frais",
                    f"ev-{pos.id}")
        return pos

    def _gerer(self, pos: PositionEv, p: dict[str, Any] | None, now: int) -> None:
        if self.mode == "simulation" and (
            pos.sortie_a_reconcilier or pos.marche in self.sorties_en_soumission
            or any(o["cote"] == "sell" and o["marche"] == pos.marche for o in self.ordres)
            or now - self._refus_ms.get("essai-sortie-" + pos.marche, -10**15) < 15_000
        ):
            return
        R = self.regles
        if p is None:
            if now - pos.t > 30_000 and now - self._refus_ms.get("hf-" + pos.marche, now) > 30_000:
                self._clore(pos, None, now, "données absentes depuis plus de 30 s : sortie prudente")
            self._refus_ms.setdefault("hf-" + pos.marche, now)
            return
        self._refus_ms.pop("hf-" + pos.marche, None)
        bid = p["bid"]
        pos.pic = max(pos.pic, bid)
        vol = p.get("volatilite_1s") or 0
        suiveur = pos.pic * (1 - max(R.suiveur_min, 3 * vol * math.sqrt(60)))
        pos.stop = max(pos.stop, suiveur if pos.pic > pos.entree * (1 + R.suiveur_min) else pos.stop)
        # Le partiel est une hypothèse d'observation, pas une consigne exécutable par le portefeuille papier.
        if self.mode == "observation" and not pos.partiel and bid >= pos.entree * (1 + R.partiel_gain):
            q = pos.qte / 2
            px = bid * (1 - glissement(q * bid, p.get("liquidite_eur_1pct")))
            pos.recu += q * px * (1 - FRAIS)
            pos.qte -= q
            pos.partiel = True
            pos.stop = max(pos.stop, pos.entree * (1 + 2 * FRAIS))
            self.journal({"id": pos.id + "-p", "ts": now, "marche": pos.marche, "origine": "sortie partielle",
                          "statut": "vente_partielle", "mode": self.mode, "score": None, "conditions": {"bid": bid},
                          "raisons": [f"+{R.partiel_gain:.0%} atteint : moitié vendue, stop remonté au prix d'entrée + frais"],
                          "prix_sortie": px, "quantite": q})
        raison = None
        if bid <= pos.stop:
            raison = "stop suiveur / stop initial atteint"
        elif (p.get("pression_acheteuse_30s") or 1) < R.essoufflement and (p.get("var_10s") or 0) < 0:
            raison = "essoufflement de la pression acheteuse"
        elif now - pos.t > R.duree_max_ms:
            raison = "durée maximale atteinte"
        if raison:
            self._clore(pos, p, now, raison)

    def _clore(self, pos: PositionEv, p: dict[str, Any] | None, now: int, raison: str) -> None:
        if self.mode == "simulation":
            self.ordres.append({"cote": "sell", "marche": pos.marche, "part": 1.0, "id": pos.id, "raison": raison})
            return
        if p is not None:
            px = p["bid"] * (1 - glissement(pos.qte * p["bid"], p.get("liquidite_eur_1pct")))
        else:
            px = pos.stop * 0.97  # hypothèse prudente sans données : glissement de 3 % sous le stop
        recu = pos.recu + pos.qte * px * (1 - FRAIS)
        res = recu - pos.cout
        self.positions.pop(pos.marche, None)
        self._refus_ms["sortie-" + pos.marche] = now
        c = {"id": pos.id, "marche": pos.marche, "entree": pos.entree, "sortie": px, "resultat_eur": res,
             "rendement": res / pos.cout, "duree_s": (now - pos.t) / 1000, "raison": raison, "mode": self.mode}
        self.clos = (self.clos + [c])[-500:]
        self.journal({"id": pos.id, "ts": pos.t, "marche": pos.marche, "origine": "clôture", "statut": "close",
                      "mode": self.mode, "score": None, "conditions": {"bid": p["bid"] if p else None},
                      "raisons": [raison], "prix_entree": pos.entree, "prix_sortie": px, "quantite": pos.qte,
                      "frais_eur": pos.cout * FRAIS / (1 + FRAIS) + recu * FRAIS, "resultat_eur": res,
                      "execution": {"glissement_modelise": True, "duree_s": c["duree_s"]}})
        self._notif("Vente (stratégie événementielle)", f"{pos.marche} : {raison} ; résultat {res:+.2f} €",
                    f"ev-v-{pos.id}")

    def constater_sortie_papier(self, pos: PositionEv, now: int, raison: str, status: str, *,
                                qte: float = 0.0, reste: float = 0.0, notionnel: float = 0.0,
                                frais: float = 0.0, verifier: bool = False) -> None:
        """En papier, seule une liquidation complète confirmée clôture la position."""
        self._refus_ms["essai-sortie-" + pos.marche] = now
        if verifier:
            pos.sortie_a_reconcilier = True
        if verifier or qte <= 0:
            return
        pos.qte = reste
        pos.qte_vendue_papier += qte
        pos.notionnel_vendu_papier += notionnel
        pos.frais_vente_papier += frais
        pos.recu += notionnel - frais
        if reste > 0:
            return
        self.positions.pop(pos.marche, None)
        self._refus_ms["sortie-" + pos.marche] = now
        moyenne = pos.notionnel_vendu_papier / pos.qte_vendue_papier
        resultat = pos.recu - pos.cout
        c = {"id": pos.id, "marche": pos.marche, "entree": pos.entree, "sortie": moyenne,
             "resultat_eur": resultat, "rendement": resultat / pos.cout,
             "duree_s": (now - pos.t) / 1000, "raison": raison, "mode": "simulation"}
        self.clos = (self.clos + [c])[-500:]
        self.journal({"id": pos.id, "ts": pos.t, "marche": pos.marche, "origine": "clôture",
                      "statut": "close", "mode": "simulation", "raisons": [raison], "prix_entree": pos.entree,
                      "prix_sortie": moyenne, "quantite": pos.qte_vendue_papier,
                      "frais_eur": (None if pos.frais_achat_papier is None
                                    else pos.frais_achat_papier + pos.frais_vente_papier),
                      "resultat_eur": resultat,
                      "execution": {"statut_ordre": status, "fills_papier_confirmes": True, "duree_s": c["duree_s"]}})
        self._notif("Vente (stratégie événementielle)",
                    f"{pos.marche} : clôture fictive confirmée, résultat {resultat:+.2f} €", f"ev-v-{pos.id}")

    def _notif(self, titre: str, msg: str, cle: str) -> None:
        if self.notifier is not None:
            self.notifier(titre, msg, cle)

    def etat(self) -> dict[str, Any]:
        n = len(self.clos)
        gains = [c["resultat_eur"] for c in self.clos]
        return {"mode": self.mode, "surveillance": self.surveillance, "budget_eur": round(self.capital * self.regles.budget_part, 2),
                "engage_eur": round(self.engage(), 2),
                "positions": {m: {"entree": p.entree, "stop": p.stop, "pic": p.pic, "partiel": p.partiel, "depuis_ms": p.t, "sortie_a_reconcilier": p.sortie_a_reconcilier}
                              for m, p in self.positions.items()},
                "performance": {"operations": n, "gagnantes": sum(1 for x in gains if x > 0),
                                "resultat_net_eur": round(sum(gains), 4), "moyenne_eur": round(sum(gains) / n, 4) if n else None,
                                "note": "observation : exécutions virtuelles au carnet réel, frais et glissement inclus ; "
                                        "aucune conclusion de rentabilité sans échantillon suffisant"},
                "derniers": self.clos[-10:]}


def _pct(x: float | None) -> str:
    return "—" if x is None else f"{x * 100:.2f} %"


def _score(p: dict[str, Any]) -> float:
    """Score de confiance EXPÉRIMENTAL (0-100, non calibré) : moyenne des critères d'entrée satisfaits."""
    pts = [(p.get("var_60s") or 0) >= 0.015, (p.get("acceleration") or 0) > 0, (p.get("pression_acheteuse_30s") or 0) >= 0.62,
           (p.get("afflux_transactions") or 0) >= 2, (p.get("desequilibre_carnet") or -1) >= 0.1]
    return round(100 * sum(pts) / len(pts), 1)


def ligne_journal(o: dict[str, Any]) -> tuple[Any, ...]:
    """Ligne SQL pour la table `opportunites`."""
    s = lambda x: None if x is None else str(x)  # noqa: E731
    return (o["id"], o["ts"], o["marche"], o.get("origine"), o["statut"], o.get("mode"), o.get("score"),
            json.dumps(o.get("conditions") or {}, default=str), json.dumps(o.get("raisons") or [], ensure_ascii=False),
            s(o.get("prix_entree")), s(o.get("prix_sortie")), s(o.get("quantite")), s(o.get("frais_eur")),
            s(o.get("resultat_eur")), json.dumps(o.get("execution") or {}, default=str), o["ts"])

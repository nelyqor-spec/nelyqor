"""Correction complémentaire du PATCH 14 — SORTIES DYNAMIQUES (OBSERVATION seulement, avant toute activation).

Réévalue chaque seconde TOUTE position ouverte, quelle que soit sa stratégie, à partir de la photographie de la seconde
(pression acheteuse/vendeuse, élan 10 s / 60 s / 5 min, accélération, déséquilibre du carnet, volatilité, support,
tendances 3/5/10/30/60 min) et décide : conserver, patienter (repli temporaire), remonter le stop, réduire de moitié ou
vendre avant le stop. Règles FIXÉES À L'AVANCE (aucun ajustement aux résultats) :

- score de retournement (0 à 7) : pression acheteuse < 40 % ; élan 60 s < −max(0,5 %, 1 σ) ; élan 10 s et 60 s négatifs
  (accélération baissière) ; élan 5 min négatif ; carnet déséquilibré à la vente (<= −0,2) ; prix sous le support ;
  tendances 3 et 5 min baissières ;
- VENTE seulement si le retournement est CONFIRMÉ : score >= 4 pendant au moins 3 secondes consécutives ET prix au moins
  1 σ sous le plus haut — un repli isolé ne fait jamais vendre (« patienter ») ;
- RÉDUCTION de moitié (une seule fois) : score >= 3 pendant 3 s avec un gain latent >= 2 %, si les deux moitiés
  respectent le minimum de Bitvavo (sinon : aucune réduction, jamais de rachat pour l'atteindre) ;
- STOP (jamais abaissé) : au prix d'entrée + frais dès +max(1,5 %, 2 σ) ; 50 % du gain maximal verrouillé dès +4 % ;
  resserré à max(1 %, 2 σ) sous le plus haut dès que le score atteint 2, SEULEMENT sur une position déjà en gain
  (jamais sur une position en perte : ce serait une vente prématurée).

Une recommandation de vente est VERROUILLÉE (une seule par position : aucune vente dupliquée). En observation, rien n'est
exécuté : la position suit ses règles actuelles et les deux résultats sont comparés.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

FRAIS, GLISS = 0.0025, 0.005
CONFIRMATION_S = 3


@dataclass
class Mesures:
    prix: float
    pression: float | None = None       # part des achats sur 30 s
    r10: float | None = None
    r60: float | None = None
    r300: float | None = None
    sigma: float | None = None          # volatilité d'une minute
    desequilibre: float | None = None   # carnet : > 0 acheteurs, < 0 vendeurs
    support: float | None = None
    tendances: dict[str, str] | None = None

    @classmethod
    def depuis_photo(cls, p: dict[str, Any]) -> Mesures:
        v1 = p.get("volatilite_1s")
        return cls(prix=float(p["bid"]), pression=p.get("pression_acheteuse_30s"), r10=p.get("var_10s"),
                   r60=p.get("var_60s"), r300=p.get("var_5min"), sigma=(v1 * 60 ** 0.5) if v1 else None,
                   desequilibre=p.get("desequilibre_carnet"), support=p.get("support_1h"), tendances=p.get("tendances"))


@dataclass
class Decision:
    action: str                     # conserver | patienter | remonter_stop | reduire | vendre
    stop: float
    score: int
    raisons: list[str]


@dataclass
class SuiviDynamique:
    entree: float
    stop: float
    pic: float = 0.0
    serie: int = 0                  # secondes consécutives de retournement (score >= 3)
    reduit: bool = False
    vendu: bool = False             # verrou : une seule recommandation de vente

    def evaluer(self, m: Mesures, valeur_eur: float | None = None, minimum_eur: float = 5.0) -> Decision:
        px = m.prix
        self.pic = max(self.pic or self.entree, px)
        s = m.sigma or 0.0
        raisons: list[str] = []
        score = 0

        def critere(cond: bool, motif: str) -> None:
            nonlocal score
            if cond:
                score += 1
                raisons.append(motif)
        critere(m.pression is not None and m.pression < 0.40, f"vendeurs dominants ({m.pression:.0%} d'achats sur 30 s)"
                if m.pression is not None else "")
        critere(m.r60 is not None and m.r60 < -max(0.005, s), "baisse marquée sur 60 s")
        critere(m.r10 is not None and m.r60 is not None and m.r10 < 0 and m.r60 < 0, "accélération baissière (10 s et 60 s)")
        critere(m.r300 is not None and m.r300 < 0, "tendance 5 min négative")
        critere(m.desequilibre is not None and m.desequilibre <= -0.2, "carnet déséquilibré à la vente")
        critere(m.support is not None and px < m.support, "prix sous le support")
        t = m.tendances or {}
        critere(t.get("3m") == "baissière" and t.get("5m") == "baissière", "bougies 3 et 5 min baissières")
        self.serie = self.serie + 1 if score >= 3 else 0
        gain, gain_pic = px / self.entree - 1, self.pic / self.entree - 1

        nouveau = self.stop
        if gain_pic >= max(0.015, 2 * s):
            nouveau = max(nouveau, self.entree * (1 + 2 * FRAIS))
        if gain_pic >= 0.04:
            nouveau = max(nouveau, self.entree * (1 + 0.5 * gain_pic))
        if score >= 2 and gain_pic >= max(0.015, 2 * s):   # resserrer seulement pour protéger un gain acquis
            nouveau = max(nouveau, self.pic * (1 - max(0.01, 2 * s)))
        nouveau = min(nouveau, px * 0.999)  # un stop au-dessus du prix serait une vente déguisée : jamais
        nouveau = max(nouveau, self.stop)   # jamais abaissé
        if self.vendu:
            return Decision("vendre", self.stop, score, ["vente déjà recommandée (verrou anti-doublon)"])
        if self.serie >= CONFIRMATION_S and score >= 4 and px <= self.pic * (1 - max(s, 0.003)):
            self.vendu = True
            return Decision("vendre", nouveau, score, ["retournement confirmé (≥ 4 signaux pendant ≥ 3 s)", *raisons])
        if (not self.reduit and self.serie >= CONFIRMATION_S and gain >= 0.02 and valeur_eur is not None
                and valeur_eur / 2 >= minimum_eur):
            self.reduit = True
            self.stop = nouveau
            return Decision("reduire", nouveau, score, ["gain à protéger et retournement probable : moitié", *raisons])
        if nouveau > self.stop:
            self.stop = nouveau
            return Decision("remonter_stop", nouveau, score, ["stop remonté (jamais abaissé)", *raisons])
        if px < self.pic * 0.995 and score < 3:
            return Decision("patienter", self.stop, score, ["repli sans retournement confirmé : conservation", *raisons])
        return Decision("conserver", self.stop, score, ["tendance favorable ou neutre", *raisons])


@dataclass
class ObservateurSorties:
    """Applique les sorties dynamiques, chaque seconde, à TOUTES les positions ouvertes (toutes stratégies), sans rien
    exécuter. Journalise chaque CHANGEMENT de décision avec ses raisons et compare, à la clôture réelle de la position,
    le résultat des règles actuelles à celui qu'aurait donné la sortie dynamique (exécution virtuelle au bid −
    glissement)."""
    journal: Any
    suivis: dict[str, dict[str, Any]] = field(default_factory=dict)       # "mode|marché" -> état
    comparaisons: list[dict[str, Any]] = field(default_factory=list)

    def seconde(self, now: int, positions: dict[str, tuple[float, float, float, str]], photos: dict[str, dict[str, Any]],
                minimum_eur: float = 5.0) -> None:
        """positions : "mode|marché" -> (prix d'entrée, quantité, stop actuel, stratégie)."""
        for cle in [c for c in self.suivis if c not in positions]:
            self._clore(cle, now)
        for cle, (entree, qte, stop, strat) in positions.items():
            mk = cle.split("|", 1)[1]
            p = photos.get(mk)
            if p is None or entree <= 0 or qte <= 0:
                continue
            e = self.suivis.get(cle)
            if e is None:
                e = self.suivis[cle] = {"suivi": SuiviDynamique(entree, stop), "q": 1.0, "recu": 0.0, "derniere": None,
                                        "dernier_bid": None, "ouverture_ms": now, "strategie": strat, "entree": entree}
            s: SuiviDynamique = e["suivi"]
            s.stop = max(s.stop, stop)                 # les protections réelles priment : jamais abaissées
            e["dernier_bid"] = float(p["bid"])
            if s.vendu:
                continue
            d = s.evaluer(Mesures.depuis_photo(p), valeur_eur=qte * float(p["bid"]) * e["q"], minimum_eur=minimum_eur)
            px = float(p["bid"]) * (1 - GLISS)
            if d.action == "vendre":
                e["recu"] += e["q"] * px * (1 - FRAIS)
                e["q"] = 0.0
            elif d.action == "reduire":
                e["recu"] += e["q"] * 0.5 * px * (1 - FRAIS)
                e["q"] *= 0.5
            change = d.action != e["derniere"]
            e["derniere"] = d.action
            # journal : chaque vente/réduction, et les autres changements au plus une fois par minute (pas de bruit)
            if d.action in ("vendre", "reduire") or (change and now - e.get("journal_ms", -10**15) >= 60_000):
                e["journal_ms"] = now
                self.journal({"id": f"sd-{cle}-{now}", "ts": now, "marche": mk, "origine": f"sortie_dynamique/{strat}",
                              "statut": f"decision_{d.action}", "mode": "observation", "score": d.score,
                              "conditions": {"bid": p["bid"], "stop_recommande": d.stop, "stop_actuel": stop,
                                             "plus_haut": s.pic, "entree": entree},
                              "raisons": d.raisons})

    def _clore(self, cle: str, now: int) -> None:
        e = self.suivis.pop(cle)
        bid = e["dernier_bid"]
        if bid is None:
            return
        reel = bid * (1 - GLISS) * (1 - FRAIS) / (e["entree"] * (1 + FRAIS)) - 1   # sortie réelle ≈ dernier bid connu
        dyn = (e["recu"] + e["q"] * bid * (1 - GLISS) * (1 - FRAIS)) / (e["entree"] * (1 + FRAIS)) - 1
        self.comparaisons = (self.comparaisons + [{"cle": cle, "ts": now, "strategie": e["strategie"],
                                                   "rendement_regles_actuelles": round(reel, 5),
                                                   "rendement_sortie_dynamique": round(dyn, 5),
                                                   "vente_dynamique_anticipee": e["suivi"].vendu}])[-300:]

    def etat(self) -> dict[str, Any]:
        c = self.comparaisons
        n = len(c)
        return {"mode": "observation", "positions_suivies": {k: {"decision": v["derniere"], "stop_recommande": v["suivi"].stop,
                                                                  "plus_haut": v["suivi"].pic, "vente_recommandee": v["suivi"].vendu}
                                                              for k, v in self.suivis.items()},
                "comparaisons": n,
                "ecart_moyen": round(sum(x["rendement_sortie_dynamique"] - x["rendement_regles_actuelles"] for x in c) / n, 5)
                if n else None,
                "note": "observation : aucune vente exécutée ; activation seulement après validation et accord du propriétaire",
                "dernieres": c[-10:]}

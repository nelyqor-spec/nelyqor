"""PATCH 29 — JOURNAL D'APPRENTISSAGE DES DÉCISIONS (observation ; ne modifie aucune stratégie active).

Pour CHAQUE opportunité examinée par le moteur principal (signal d'une stratégie active), acceptée ou refusée :
* le prix d'entrée potentiel (meilleure offre de vente au moment de la décision : prix exécutable à l'achat) ;
* la raison exacte de la décision et son motif ;
* le prix vendable (meilleure offre d'achat) relevé 1, 5, 15, 30 et 60 minutes après, avec le retard réel du relevé ;
* le résultat potentiel APRÈS FRAIS à chaque horizon (achat à l'offre, frais preneur ; revente à la demande, frais
  preneur : l'écart achat/vente est donc compté) ;
* la qualité du point d'entrée (où se situe le prix d'entrée dans la fourchette des 60 minutes suivantes) ;
* la qualité du point de sortie (sortie à 60 minutes comparée à la meilleure sortie possible dans l'heure).

Règles :
* une seule entrée par marché et par stratégie et par heure (le moteur décide chaque minute ; un même signal n'est
  pas compté 60 fois) ; une acceptation est toujours journalisée ;
* un relevé arrivé avec plus de 50 % de retard sur son horizon (30 s au moins) est marqué « en retard » et exclu des
  moyennes ; une entrée incomplète après 3 heures est close « non évaluable » : aucun prix n'est imputé ;
* les cumuls par décision, motif et horizon sont conservés depuis l'origine ; les 500 dernières entrées sont gardées.
Aucune stratégie, aucun seuil et aucune décision ne sont modifiés automatiquement : ce journal sert à ÉVALUER.
"""
from __future__ import annotations

from collections import deque
from collections.abc import Callable
from typing import Any

from .explication import _main_motif

VERSION = 1
CLE = "journal_decisions_simulation"
HORIZONS_MIN = (1, 5, 15, 30, 60)
MINUTE = 60_000
FRAIS = 0.0025
EXPIRATION_MS = 3 * 3_600_000
DEDUP_MS = 3_600_000


def net(prix_achat: float, prix_vente: float, frais: float = FRAIS) -> float:
    """Résultat net d'un achat à `prix_achat` et d'une revente à `prix_vente`, frais preneur des deux ordres."""
    return prix_vente * (1 - frais) / (prix_achat * (1 + frais)) - 1


def tolerance_ms(h: int) -> int:
    return max(30_000, h * MINUTE // 2)


def qualite(score: float | None) -> str:
    if score is None:
        return "non évaluable"
    return "bonne" if score >= 2 / 3 else "moyenne" if score >= 1 / 3 else "mauvaise"


class JournalDecisions:
    def __init__(self, capacite: int = 500) -> None:
        self.ouverts: dict[str, dict[str, Any]] = {}
        self.clos: deque[dict[str, Any]] = deque(maxlen=capacite)
        self.cumul: dict[str, Any] = {}
        self.dernier: dict[str, int] = {}          # (marché|stratégie) -> horodatage de la dernière entrée
        self.compteur = 0

    # ------------------------------------------------------------------ enregistrement
    def ouvrir(self, ent: dict[str, Any], now: int, prix_achat: float | None) -> bool:
        """`ent` : entrée du cycle de décision (marché, stratégie, acceptée, raisons). Renvoie True si journalisée."""
        strat, mk = str(ent.get("strategy") or "-"), str(ent.get("market") or "")
        if strat == "-" or not mk or not prix_achat or prix_achat <= 0:
            return False
        accepte = bool(ent.get("accepted"))
        cle = f"{mk}|{strat}"
        if not accepte and now - self.dernier.get(cle, -10 ** 15) < DEDUP_MS:
            return False
        raisons = [str(x) for x in (ent.get("reasons") or [])]
        code, libelle = ("achat", "Achat accepté") if accepte else _main_motif(raisons)
        self.compteur += 1
        rid = f"{now}-{self.compteur}"
        self.ouverts[rid] = {"id": rid, "ts": now, "marche": mk, "strategie": strat,
                             "decision": "acceptee" if accepte else "refusee", "motif": code, "motif_libelle": libelle,
                             "raison": raisons[-1][:240] if raisons else "", "prix_entree": float(prix_achat),
                             "methode": (ent.get("indicateurs") or {}).get("methode"),
                             "points": {}, "min_vente": None, "max_vente": None}
        self.dernier[cle] = now
        return True

    # ------------------------------------------------------------------ relevés
    def observer(self, now: int, prix_vente: Callable[[str], tuple[float, int] | None]) -> int:
        """Relève le prix vendable (prix, horodatage de réception) des marchés suivis ; complète les horizons échus avec
        un prix reçu APRÈS l'échéance (jamais un prix plus ancien). Renvoie le nombre d'entrées closes."""
        clos = 0
        for rid in list(self.ouverts):
            e = self.ouverts[rid]
            if now - e["ts"] > EXPIRATION_MS:
                self._clore(rid, now, complet=False)
                clos += 1
                continue
            lu = prix_vente(e["marche"])
            if lu is None or lu[0] is None or lu[0] <= 0:
                continue
            b, t_prix = float(lu[0]), int(lu[1])
            if t_prix < e["ts"]:
                continue                                   # prix antérieur à la décision : aucun relevé
            if t_prix - e["ts"] <= 60 * MINUTE + tolerance_ms(60):
                e["min_vente"] = b if e["min_vente"] is None else min(e["min_vente"], b)
                e["max_vente"] = b if e["max_vente"] is None else max(e["max_vente"], b)
            for h in HORIZONS_MIN:
                cle = str(h)
                du = e["ts"] + h * MINUTE
                if cle in e["points"] or t_prix < du:
                    continue
                retard = t_prix - du
                e["points"][cle] = {"prix": b, "net": round(net(e["prix_entree"], b), 6),
                                    "retard_s": round(retard / 1000, 1), "en_retard": retard > tolerance_ms(h)}
            if all(str(h) in e["points"] for h in HORIZONS_MIN):
                self._clore(rid, now, complet=True)
                clos += 1
        return clos

    def _clore(self, rid: str, now: int, complet: bool) -> None:
        e = self.ouverts.pop(rid)
        lo, hi, p60 = e["min_vente"], e["max_vente"], (e["points"].get("60") or {})
        ok60 = complet and p60 and not p60.get("en_retard")
        score_e = score_s = None
        if ok60 and lo is not None and hi is not None and hi > lo:
            # entrée : 1 = achat au plus bas de l'heure suivante, 0 = au plus haut (prix vendables observés)
            score_e = max(0.0, min(1.0, (hi - e["prix_entree"]) / (hi - lo)))
            # sortie à 60 min : 1 = au plus haut de l'heure, 0 = au plus bas
            score_s = max(0.0, min(1.0, (p60["prix"] - lo) / (hi - lo)))
        e.update({"clos_ms": now, "statut": "complet" if ok60 else "non évaluable",
                  "meilleur_net_possible": round(net(e["prix_entree"], hi), 6) if ok60 and hi else None,
                  "pire_net": round(net(e["prix_entree"], lo), 6) if ok60 and lo else None,
                  "qualite_entree": qualite(score_e), "score_entree": None if score_e is None else round(score_e, 3),
                  "qualite_sortie_60": qualite(score_s), "score_sortie_60": None if score_s is None else round(score_s, 3)})
        self.clos.append(e)
        self._cumuler(e)

    def _cumuler(self, e: dict[str, Any]) -> None:
        for cle in ("toutes", f"{e['decision']}:{e['motif']}", e["decision"]):
            c = self.cumul.setdefault(cle, {"n": 0, "non_evaluables": 0, "horizons": {}, "score_entree": [0, 0.0],
                                            "score_sortie_60": [0, 0.0]})
            c["n"] += 1
            if e.get("statut") != "complet":
                c["non_evaluables"] += 1
            for h, p in (e.get("points") or {}).items():
                if p.get("en_retard"):
                    continue
                hz = c["horizons"].setdefault(h, {"n": 0, "somme_net": 0.0, "gagnants": 0})
                hz["n"] += 1
                hz["somme_net"] += float(p["net"])
                hz["gagnants"] += int(float(p["net"]) > 0)
            for k in ("score_entree", "score_sortie_60"):
                if e.get(k) is not None:
                    c[k][0] += 1
                    c[k][1] += float(e[k])

    # ------------------------------------------------------------------ publication
    def resume(self) -> dict[str, Any]:
        def lire(c: dict[str, Any]) -> dict[str, Any]:
            hz = {h: {"n": v["n"], "net_moyen": round(v["somme_net"] / v["n"], 5) if v["n"] else None,
                      "part_gagnante": round(v["gagnants"] / v["n"], 3) if v["n"] else None}
                  for h, v in sorted(c["horizons"].items(), key=lambda x: int(x[0]))}
            se, ss = c["score_entree"], c["score_sortie_60"]
            return {"n": c["n"], "non_evaluables": c["non_evaluables"], "horizons": hz,
                    "score_entree_moyen": round(se[1] / se[0], 3) if se[0] else None,
                    "score_sortie_60_moyen": round(ss[1] / ss[0], 3) if ss[0] else None}

        return {"version": VERSION, "horizons_min": list(HORIZONS_MIN), "en_cours": len(self.ouverts),
                "cumul": {k: lire(v) for k, v in sorted(self.cumul.items())},
                "dernieres": list(self.clos)[-40:][::-1],
                "methode": "prix d'entrée = meilleure offre de vente à la décision ; prix de sortie = meilleure offre "
                           "d'achat relevée à chaque horizon ; frais preneur de 0,25 % à l'achat et à la vente",
                "note": "Observation : aucune stratégie, aucun seuil et aucune décision ne sont modifiés "
                        "automatiquement. Les relevés en retard et les entrées incomplètes sont exclus des moyennes."}

    def etat(self) -> dict[str, Any]:
        if self.dernier:
            limite = max(self.dernier.values()) - DEDUP_MS
            self.dernier = {k: v for k, v in self.dernier.items() if v >= limite}
        return {"version": VERSION, "ouverts": list(self.ouverts.values()), "clos": list(self.clos),
                "cumul": self.cumul, "dernier": self.dernier, "compteur": self.compteur}

    def restaurer(self, d: dict[str, Any] | None) -> None:
        if not d or int(d.get("version") or 0) != VERSION:
            return
        self.ouverts = {e["id"]: e for e in d.get("ouverts") or [] if "id" in e}
        self.clos.extend(d.get("clos") or [])
        self.cumul = dict(d.get("cumul") or {})
        self.dernier = {str(k): int(v) for k, v in (d.get("dernier") or {}).items()}
        self.compteur = int(d.get("compteur") or 0)

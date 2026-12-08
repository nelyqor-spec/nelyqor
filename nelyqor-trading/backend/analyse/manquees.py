"""PATCH 23 (détection active) — JOURNAL DES OPPORTUNITÉS MANQUÉES (observation seule, ne décide rien).

Chaque mouvement HAUSSIER significatif détecté par le flux temps réel (`reactif.Reacteur`) ouvre une entrée, avec ce
que le moteur en a fait sur le moment (achat, refus et ses raisons, aucun signal…). Le prix est ensuite relevé à
+5, +15 et +60 min. À +60 min, l'entrée est CLASSÉE rétrospectivement :
- « hausse réelle »  : le prix a monté d'au moins le coût aller-retour (frais, écart, glissement) ;
- « fausse alerte »  : non — ne pas avoir acheté était alors le bon choix.
Une hausse manquée n'est PAS automatiquement une erreur : le refus d'un signal par la garde statistique, le budget
de risque ou un minimum de l'échange est une protection voulue. Le journal sert à MESURER les causes (signal tardif,
seuil, refus, données manquantes ou désynchronisées, latence, capital ou minimum, autre position), jamais à
abaisser un seuil automatiquement.
"""
from __future__ import annotations

from collections import deque
from typing import Any

from . import contrefactuel as CF
from .explication import _main_motif

COUT_ALLER_RETOUR = 2 * (0.0025 + 0.0005 + 0.001)
CONTROLES_MIN = (5, 15, 60)
DEDOUBLONNAGE_MS = 10 * 60_000
LATENCE_EXCESSIVE_MS = 1_000

# causes (libellés affichés) — l'ordre des règles compte : la première qui s'applique est retenue
CAUSES = {
    "capture": "achat effectué",
    "tardif": "signal tardif (achat bien après le début du mouvement)",
    "aucun_signal": "aucune stratégie n'a signalé (règles d'entrée non remplies)",
    "garde_historique": "garde : historique insuffisant (moins de 250 bougies ou de 20 cycles passés)",
    "garde_esperance": "garde : espérance nette négative ou nulle après frais",
    "garde_seuil": "garde : seuil statistique non atteint (t sous le seuil corrigé)",
    "garde": "garde statistique (détail non conservé : entrées antérieures au PATCH 28)",
    "risque": "refus par les protections de risque",
    "capital": "capital disponible ou minimum de l'échange insuffisant",
    "donnees": "données manquantes, périmées ou désynchronisées",
    "latence": "latence excessive (traitement ou réseau)",
    "autre_position": "bloqué par une position ou une décision existante",
    "non_eligible": "marché non éligible (liquidité, cotation)",
    "autre": "autre refus",
}


def classer_cause(resultat: str, raisons: list[str], latence_ms: float | None, retard_ms: float | None = None) -> str:
    """Cause d'une hausse non achetée. PATCH 25 : le MOTIF RÉEL de la décision passe AVANT la latence. Avant, toute
    attente > 1 s dans la file (par exemple pendant le cycle de décision de 60 s) classait la hausse en « latence »
    même quand AUCUNE stratégie n'avait signalé ou que la garde avait refusé : la latence n'était alors pas la cause.
    La latence n'est retenue comme cause que si rien d'autre n'explique le résultat ; elle est toujours enregistrée à
    part (`latence_excessive`)."""
    texte = " ".join(str(r) for r in raisons).lower()
    if resultat == "achat accepté":
        return "tardif" if retard_ms is not None and retard_ms > 5 * 60_000 else "capture"
    if resultat == "aucun signal":
        return "aucun_signal"
    if resultat == "non éligible":
        return "non_eligible"
    if any(k in texte for k in ("périm", "donnée", "désynchron", "resync", "flux", "absent")):
        return "donnees"
    # PATCH 28 : les trois refus de la garde sont distingués, AVANT le capital (« historique insuffisant » contient
    # « insuffisant » et était classé à tort en « capital ou minimum »)
    code = _main_motif([str(r) for r in raisons])[0]
    if code in GARDES:
        return GARDES[code]
    if any(k in texte for k in ("minimum", "capital", "liquidit", "solde", "budget", "trésorerie", "insuffisant")):
        return "capital"
    if any(k in texte for k in ("historique insuffisant", "cycles complets")):
        return "garde_historique"
    if "espérance" in texte and ("négative" in texte or "nulle" in texte):
        return "garde_esperance"
    if any(k in texte for k in ("garde", "statistique", "seuil t", " t ", "avantage net")):
        return "garde_seuil"
    if any(k in texte for k in ("enchaînement", "déjà", "position", "en attente", "intention")):
        return "autre_position"
    if any(k in texte for k in ("risque", "exposition", "volatil", "écart", "spread", "pause", "arrêt")):
        return "risque"
    if latence_ms is not None and latence_ms > LATENCE_EXCESSIVE_MS:
        return "latence"
    return "autre"


GARDES = {"historique_insuffisant": "garde_historique", "rentabilite": "garde_esperance",
          "seuil_statistique": "garde_seuil"}
CAUSES_GARDE = ("garde_historique", "garde_esperance", "garde_seuil", "garde")
VERSION = 3


class JournalManquees:
    def __init__(self, capacite: int = 300) -> None:
        self.reclasse: dict[str, Any] | None = None
        self.ouvertes: dict[str, dict[str, Any]] = {}
        self.closes: deque[dict[str, Any]] = deque(maxlen=capacite)
        self.compteurs: dict[str, dict[str, int]] = {}
        self.reclasse_p28: dict[str, Any] | None = None

    def ouvrir(self, ev: dict[str, Any], res: dict[str, Any], maintenant_ms: int,
               latence_ms: float | None = None, atr: float | None = None) -> dict[str, Any] | None:
        """Mouvement haussier significatif + ce que le moteur en a fait. Une entrée ouverte par marché à la fois."""
        if ev.get("sens") != "hausse" or not ev.get("prix"):
            return None
        mk = ev["market"]
        o = self.ouvertes.get(mk)
        if o is not None:
            if res.get("resultat") == "achat accepté" and o["cause"] != "capture":   # achat après le début du mouvement
                o["retard_ms"] = maintenant_ms - o["t"]
                o["cause"] = classer_cause("achat accepté", [], None, o["retard_ms"])
                o["resultat"] = "achat accepté"
                o["prix_achat_signal"] = ev["prix"]
            return None
        t = int(ev.get("ts_echange_ms") or maintenant_ms)
        e = {"marche": mk, "t": t, "prix": float(ev["prix"]), "motif": ev.get("motif"),
             "variation_10s": ev.get("variation_10s"), "resultat": res.get("resultat"),
             "raisons": list(res.get("raisons") or [])[-3:], "latence_ms": latence_ms, "retard_ms": None,
             "latence_excessive": bool(latence_ms is not None and latence_ms > LATENCE_EXCESSIVE_MS),
             "etapes_ms": res.get("etapes_ms"),
             "cause": classer_cause(str(res.get("resultat")), list(res.get("raisons") or []), latence_ms),
             "controles": {},
             # PATCH 28 : stop initial du moteur (2,5 ATR 1 h connus au moment du refus), pour le contrefactuel
             "atr_1h": atr, "stop_contrefactuel": CF.stop_initial(float(ev["prix"]), atr)}
        if e["cause"] == "capture":
            e["retard_ms"] = maintenant_ms - t
        self.ouvertes[mk] = e
        return e

    def mettre_a_jour(self, prix: dict[str, float], maintenant_ms: int) -> int:
        """Relève les prix aux contrôles échus et classe les entrées de plus de 60 min. Renvoie le nombre classé."""
        n = 0
        for mk in list(self.ouvertes):
            e = self.ouvertes[mk]
            p = prix.get(mk)
            for m in CONTROLES_MIN:
                if str(m) not in e["controles"] and maintenant_ms - e["t"] >= m * 60_000 and p:
                    e["controles"][str(m)] = round(p / e["prix"] - 1, 5)
            if maintenant_ms - e["t"] < max(CONTROLES_MIN) * 60_000:
                continue
            vals = list(e["controles"].values())
            meilleur = max(vals) if vals else None
            e["issue"] = ("inconnue (prix non relevé)" if meilleur is None else
                          "hausse réelle" if meilleur >= COUT_ALLER_RETOUR else "fausse alerte")
            e["manquee"] = e["issue"] == "hausse réelle" and e["cause"] != "capture"
            e["erreur_probable"] = e["manquee"] and e["cause"] in ("tardif", "donnees", "latence")
            self.closes.append(e)
            c = self.compteurs.setdefault(e["cause"], {})
            c[e["issue"]] = c.get(e["issue"], 0) + 1
            del self.ouvertes[mk]
            n += 1
        return n

    def etat(self) -> dict[str, Any]:
        """État COMPLET (entrées suivies, entrées classées, compteurs) : enregistré à chaque publication et relu au
        démarrage, pour qu'un redémarrage ou une mise à jour ne perde jamais ce qui a été appris."""
        return {"version": VERSION, "ouvertes": dict(self.ouvertes), "closes": list(self.closes),
                "compteurs": {k: dict(v) for k, v in self.compteurs.items()}}

    def restaurer(self, etat: Any) -> bool:
        """Recharge un état enregistré par `etat()`. Une donnée illisible est ignorée (journal vide), jamais fatale.
        PATCH 25 : un état de version 1 est RECLASSÉ avec la nouvelle règle (motif réel avant la latence) à partir des
        résultats et raisons enregistrés ; les compteurs sont recalculés des entrées classées quand elles sont toutes
        conservées, sinon seules les entrées conservées sont reclassées (les compteurs anciens restent, signalés)."""
        if not isinstance(etat, dict) or etat.get("version") not in (1, 2, 3):
            return False
        try:
            ouvertes = {str(k): dict(v) for k, v in (etat.get("ouvertes") or {}).items()}
            closes = [dict(e) for e in (etat.get("closes") or [])]
            compteurs = {str(k): {str(i): int(n) for i, n in dict(v).items()}
                         for k, v in (etat.get("compteurs") or {}).items()}
        except (TypeError, ValueError):
            return False
        if etat.get("version") == 1:
            complet = sum(sum(c.values()) for c in compteurs.values()) == len(closes)
            for e in [*ouvertes.values(), *closes]:
                if e.get("cause") in ("capture", "tardif"):
                    continue
                lat = e.get("latence_ms")
                e["latence_excessive"] = bool(lat is not None and lat > LATENCE_EXCESSIVE_MS)
                e["cause_avant_patch25"] = e.get("cause")
                e["cause"] = classer_cause(str(e.get("resultat")), list(e.get("raisons") or []), lat)
                if "issue" in e:
                    e["erreur_probable"] = bool(e.get("manquee")) and e["cause"] in ("tardif", "donnees", "latence")
            if complet:
                compteurs = {}
                for e in closes:
                    c = compteurs.setdefault(e["cause"], {})
                    c[e["issue"]] = c.get(e["issue"], 0) + 1
            self.reclasse = {"complet": complet, "entrees": len(closes)}
        if etat.get("version") in (1, 2):
            compteurs = self._reclasser_patch28(ouvertes, closes, compteurs)
        self.ouvertes = ouvertes
        self.closes = deque(closes, maxlen=self.closes.maxlen)
        self.compteurs = compteurs
        return True

    def _reclasser_patch28(self, ouvertes: dict[str, dict[str, Any]], closes: list[dict[str, Any]],
                           compteurs: dict[str, dict[str, int]]) -> dict[str, dict[str, int]]:
        """PATCH 28 : reclasse les entrées CONSERVÉES avec la nouvelle règle (trois refus de la garde distingués,
        « historique insuffisant » sorti de « capital »). Les compteurs cumulés sont corrigés exactement du changement
        de chaque entrée conservée ; les entrées plus anciennes (au-delà des 300 conservées) gardent leur classement,
        y compris « garde » sans détail, signalé comme tel. Aucune entrée n'est supprimée."""
        deplacees = 0
        for e in [*ouvertes.values(), *closes]:
            if e.get("cause") in ("capture", "tardif"):
                continue
            nouvelle = classer_cause(str(e.get("resultat")), list(e.get("raisons") or []), e.get("latence_ms"))
            if nouvelle == e.get("cause"):
                continue
            ancienne = e.get("cause")
            e["cause_avant_patch28"] = ancienne
            e["cause"] = nouvelle
            if "issue" in e:
                e["erreur_probable"] = bool(e.get("manquee")) and nouvelle in ("tardif", "donnees", "latence")
                c = compteurs.get(str(ancienne), {})
                if c.get(e["issue"], 0) > 0:
                    c[e["issue"]] -= 1
                    if not any(c.values()):
                        compteurs.pop(str(ancienne), None)
                n = compteurs.setdefault(nouvelle, {})
                n[e["issue"]] = n.get(e["issue"], 0) + 1
                deplacees += 1
        self.reclasse_p28 = {"entrees_reclassees": deplacees, "conservees": len(closes)}
        return compteurs

    def contrefactuels(self, fournisseur: Any, maintenant_ms: int, limite: int = 50) -> int:
        """PATCH 28 : rentabilité contrefactuelle des entrées classées NON achetées, dès que 240 min (horizon de
        jugement) se sont écoulées. `fournisseur` : CF.Fournisseur (bougies 5 min réelles, ATR 1 h connu au moment du
        refus). Calculée une seule fois par entrée ; bornée par cycle."""
        n = 0
        for e in self.closes:
            if n >= limite:
                break
            if "contrefactuel" in e or e.get("cause") == "capture":
                continue
            if maintenant_ms < int(e["t"]) + (CF.SORTIES[CF.SORTIE_JUGEMENT] + 10) * 60_000:
                continue
            b = CF.preparer(e, float(e["prix"]), e["marche"], int(e["t"]), fournisseur)
            if b is False:
                continue
            e["contrefactuel"] = CF.simuler(float(e["prix"]), int(e["t"]), b,  # type: ignore[arg-type]
                                            e.get("stop_contrefactuel"), e.get("atr_1h"), prix_executable=False)
            n += 1
        return n

    @staticmethod
    def _bilan(closes: list[dict[str, Any]]) -> dict[str, Any]:
        par: dict[str, dict[str, int]] = {}
        for e in closes:
            c = par.setdefault(e.get("cause", "autre"), {})
            c[e.get("issue", "?")] = c.get(e.get("issue", "?"), 0) + 1
        return {"classees": len(closes), "hausses_reelles": sum(1 for e in closes if e.get("issue") == "hausse réelle"),
                "manquees": sum(1 for e in closes if e.get("manquee")),
                "erreurs_probables": sum(1 for e in closes if e.get("erreur_probable")),
                "latence_excessive": sum(1 for e in closes if e.get("latence_excessive")),
                "par_cause": {k: {"total": sum(v.values()), "hausses_reelles": v.get("hausse réelle", 0),
                                  "libelle": CAUSES.get(k, k)} for k, v in par.items()},
                "premier_ms": min((int(e["t"]) for e in closes), default=None),
                "dernier_ms": max((int(e["t"]) for e in closes), default=None)}

    def periodes(self, depart_ms: int | None) -> dict[str, Any]:
        """PATCH 25 : statistiques séparées AVANT et DEPUIS le nouveau départ (date du départ appliqué), à partir des
        entrées classées conservées (les 300 dernières)."""
        closes = list(self.closes)
        if not depart_ms:
            return {"depart_ms": None, "toutes": self._bilan(closes)}
        return {"depart_ms": int(depart_ms),
                "avant_depart": self._bilan([e for e in closes if int(e.get("t", 0)) < depart_ms]),
                "depuis_depart": self._bilan([e for e in closes if int(e.get("t", 0)) >= depart_ms])}

    def cumul(self) -> dict[str, Any]:
        """Statistiques CUMULÉES depuis l'origine du journal (compteurs persistants, jamais tronqués)."""
        hausses = {k: c.get("hausse réelle", 0) for k, c in self.compteurs.items()}
        return {"classees": sum(sum(c.values()) for c in self.compteurs.values()),
                "hausses_reelles": sum(hausses.values()),
                "manquees": sum(n for k, n in hausses.items() if k != "capture"),
                "erreurs_probables": sum(n for k, n in hausses.items() if k in ("tardif", "donnees", "latence"))}

    def resume(self, depart_ms: int | None = None) -> dict[str, Any]:
        """PATCH 28 : deux périmètres DISTINCTS, jamais mélangés dans un même chiffre :
        - « cumul » : depuis l'origine du journal (compteurs persistants) — chiffres principaux et détail par cause ;
        - « fenetre » : les 300 dernières entrées classées conservées (détail, latence, contrefactuel).
        Avant : « hausses réelles non achetées » venait des 300 dernières entrées et le détail par cause du cumul
        (65 affichées contre 71 dans le détail)."""
        par_cause = []
        for k, c in sorted(self.compteurs.items(), key=lambda kv: -sum(kv[1].values())):
            par_cause.append({"cause": k, "libelle": CAUSES.get(k, k), "total": sum(c.values()),
                              "hausses_reelles": c.get("hausse réelle", 0), "fausses_alertes": c.get("fausse alerte", 0),
                              "inconnues": c.get("inconnue (prix non relevé)", 0)})
        closes = list(self.closes)
        cumul = self.cumul()
        fenetre = self._bilan(closes)
        fenetre["capacite"] = self.closes.maxlen
        refus = [e for e in closes if e.get("cause") in CAUSES_GARDE and "contrefactuel" in e]
        contre = {"methode": CF.__doc__.strip().split("\n\n", 1)[1] if CF.__doc__ else "",
                  "garde_toutes": CF.agreger([e["contrefactuel"] for e in refus]),
                  "par_cause": {k: CF.agreger([e["contrefactuel"] for e in refus if e["cause"] == k])
                                for k in CAUSES_GARDE if any(e["cause"] == k for e in refus)},
                  "autres_causes": CF.agreger([e["contrefactuel"] for e in closes if "contrefactuel" in e
                                               and e.get("cause") not in CAUSES_GARDE])}
        return {"perimetre": "cumul depuis l'origine du journal (compteurs persistants)",
                "en_suivi": len(self.ouvertes), **cumul,
                "par_cause": par_cause, "cumul": cumul, "fenetre": fenetre,
                "dernieres": closes[-60:][::-1], "cout_aller_retour": COUT_ALLER_RETOUR,
                "latence_excessive": fenetre["latence_excessive"],
                "contrefactuel": contre,
                "periodes": self.periodes(depart_ms), "reclassement_patch25": self.reclasse,
                "reclassement_patch28": self.reclasse_p28,
                "note": "Une hausse manquée n'est pas automatiquement une erreur : un refus par la garde statistique, "
                        "le risque ou un minimum de l'échange est une protection voulue. « Hausse réelle » = le prix a "
                        "dépassé le coût aller-retour à l'un des contrôles (5, 15 ou 60 min) : ce n'est pas un gain "
                        "réalisable (pas de stop, vente au meilleur moment) ; voir la rentabilité contrefactuelle. "
                        "Aucun seuil n'est modifié automatiquement à partir de ce journal."}

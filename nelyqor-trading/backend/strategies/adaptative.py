"""PATCH 14 final — TRADING ADAPTATIF À COURT TERME (laboratoire + observation ; jamais le réel).

Cycle recherché : ACHETER → CONSERVER → VENDRE → ATTENDRE (en euros) → RACHETER, sur des cryptomonnaies ÉTABLIES et
liquides. Le même code sert à l'étude historique (scripts/etude_adaptative.py) et à l'observation en direct (moteur),
pour que ce qui est mesuré soit exactement ce qui tourne.

1. Coûts (`couts`) : frais réellement applicables (taker 0,25 % ; maker 0,15 % seulement en comparaison, jamais supposé
   exécuté), spread compté UNE fois par aller-retour (moitié à l'achat, moitié à la vente), glissement selon la taille
   de l'ordre rapportée au volume par minute. Aucun double comptage.
2. Régime (`regime`) : haussier, baissier, latéral, fortement volatil, faiblement liquide, retournement potentiel.
3. Configurations d'achat (`configurations`) : début de tendance, reprise après baisse, rebond sur support, cassure de
   résistance avec volume, retour à la moyenne en marché latéral — jamais « parce que ça monte déjà fort ».
4. Sorties : protections (stop selon la volatilité, jamais abaissé) + sorties dynamiques (sortie_dynamique.SuiviDynamique)
   + « potentiel insuffisant » (stagnation) + durée maximale. Aucune durée minimale de détention.
5. Apprentissage SANS anticipation (`Apprentissage`) : chaque signal est suivi virtuellement jusqu'à sa sortie ; son
   résultat NET n'est utilisable qu'après sa sortie. Un achat n'est autorisé que si les résultats passés de la même
   configuration dans le même régime montrent une espérance nette POSITIVE (n >= 30, borne basse moyenne − 1 écart-type
   de la moyenne > 0). Sinon : le robot RESTE EN EUROS. Un rachat suit exactement la même règle (espérance du rachat
   comparée à celle de rester en euros), sans exiger un prix plus bas.
"""
from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any

import numpy as np
import pandas as pd

from ..execution.sortie_dynamique import Mesures, SuiviDynamique

FRAIS_TAKER, FRAIS_MAKER = 0.0025, 0.0015
GLISS_BASE = 0.0005
MINIMUM_EUR = 5.0
REGIMES = ("haussier", "baissier", "lateral", "volatil", "peu_liquide", "retournement")
CONFIGS = ("debut_tendance", "reprise_apres_baisse", "rebond_support", "cassure_resistance", "retour_moyenne")
DUREE_MAX_MIN, STAGNATION_MIN = 240, 120
N_MIN_APPRENTISSAGE = 30


# ------------------------------------------------------------------ coûts
def couts(spread_rel: float, montant_eur: float, volume_minute_eur: float, frais: float = FRAIS_TAKER) -> dict[str, float]:
    """Coût d'un aller-retour (achat + vente) en fraction du montant. Spread : une fois (moitié par ordre)."""
    # glissement : base + part de l'ordre rapportée au volume d'une minute (un ordre au marché consomme la profondeur du
    # carnet, en général bien supérieure au volume d'une minute sur un marché établi), plafonné à 0,5 % par ordre
    gliss = min(0.005, GLISS_BASE + 0.1 * montant_eur / max(volume_minute_eur, 1.0))
    total = 2 * frais + max(spread_rel, 0.0) + 2 * gliss
    return {"frais": 2 * frais, "spread": max(spread_rel, 0.0), "glissement": 2 * gliss, "total": total,
            "par_ordre": frais + max(spread_rel, 0.0) / 2 + gliss}


# ------------------------------------------------------------------ caractéristiques (bougies 1 min CLÔTURÉES)
def caracteristiques(o: np.ndarray, h: np.ndarray, lo: np.ndarray, c: np.ndarray, v: np.ndarray) -> dict[str, np.ndarray]:
    """Toutes les valeurs à l'indice i n'utilisent que les bougies <= i."""
    s = pd.Series(c)
    r1 = np.concatenate(([np.nan], c[1:] / c[:-1] - 1))
    sig = pd.Series(r1).rolling(60, min_periods=30).std().to_numpy()
    tr = np.maximum(h - lo, np.abs(h - np.concatenate(([c[0]], c[:-1]))))
    eur = v * c
    f = {
        "r1": r1, "sigma": sig,
        "sigma_ref": pd.Series(sig).rolling(4320, min_periods=720).mean().to_numpy(),
        "r5": s.pct_change(5).to_numpy(), "r15": s.pct_change(15).to_numpy(), "r240": s.pct_change(240).to_numpy(),
        "ema30": s.ewm(span=30, adjust=False).mean().to_numpy(), "ema240": s.ewm(span=240, adjust=False).mean().to_numpy(),
        "hi240": pd.Series(h).rolling(240, min_periods=120).max().shift(1).to_numpy(),
        "lo240": pd.Series(lo).rolling(240, min_periods=120).min().shift(1).to_numpy(),
        "moy60": s.rolling(60, min_periods=30).mean().to_numpy(),
        "et60": s.rolling(60, min_periods=30).std().to_numpy(),
        "hi5": pd.Series(h).rolling(5).max().shift(1).to_numpy(),
        "volrel": eur / pd.Series(eur).rolling(60, min_periods=30).mean().shift(1).to_numpy(),
        "vol_min_eur": pd.Series(eur).rolling(60, min_periods=30).mean().to_numpy(),
        "atr15": pd.Series(tr).rolling(15, min_periods=5).mean().to_numpy(),
    }
    for n in (3, 5):    # tendance des 5 dernières bougies de n minutes CLÔTURÉES (comme l'analyse à la seconde)
        f[f"tend{n}"] = s.pct_change(5 * n).to_numpy()
    return f


def _ok(*xs: float) -> bool:
    return all(x == x and x is not None for x in xs)


def regime(f: dict[str, np.ndarray], i: int, c: float) -> str:
    sg, ref, r15, r240 = f["sigma"][i], f["sigma_ref"][i], f["r15"][i], f["r240"][i]
    if not _ok(sg, r15, r240) or sg <= 0:
        return "inconnu"
    if not f["vol_min_eur"][i] >= 1000:
        return "peu_liquide"
    if _ok(ref) and sg > 2.5 * ref:
        return "volatil"
    s15, s240 = sg * math.sqrt(15), sg * math.sqrt(240)
    if (r240 > 1.5 * s240 and r15 < -1.5 * s15) or (r240 < -1.5 * s240 and r15 > 1.5 * s15):
        return "retournement"
    if r240 > s240 and c > f["ema240"][i]:
        return "haussier"
    if r240 < -s240 and c < f["ema240"][i]:
        return "baissier"
    return "lateral"


def configurations(f: dict[str, np.ndarray], i: int, o: float, h: float, lo: float, c: float, reg: str) -> list[str]:
    """Configurations d'achat présentes à la clôture de la bougie i (aucune ne repose sur une hausse déjà forte)."""
    if reg in ("inconnu", "peu_liquide", "volatil") or i < 1:
        return []
    sg = f["sigma"][i]
    s15, s240 = sg * math.sqrt(15), sg * math.sqrt(240)
    out = []
    ema30, prev_c = f["ema30"][i], c / (1 + f["r1"][i])
    if reg == "haussier" and c > ema30 and prev_c <= f["ema30"][i - 1] \
            and f["r15"][i] > 0 and _ok(f["hi240"][i]) and c <= f["hi240"][i] and f["r15"][i] < 2 * s15:
        out.append("debut_tendance")
    if f["r240"][i] < -s240 and f["r15"][i] > s15 and c > ema30 and _ok(f["hi5"][i]) and c > f["hi5"][i] and f["r15"][i] < 3 * s15:
        out.append("reprise_apres_baisse")
    if reg in ("lateral", "haussier") and _ok(f["lo240"][i]) and lo <= f["lo240"][i] * 1.002 and c > o \
            and c > lo + 0.5 * (h - lo) and f["volrel"][i] >= 1.2:
        out.append("rebond_support")
    if reg in ("lateral", "haussier") and _ok(f["hi240"][i]) and c > f["hi240"][i] and f["volrel"][i] >= 2 and f["r15"][i] < 3 * s15:
        out.append("cassure_resistance")
    if reg == "lateral" and _ok(f["et60"][i]) and f["et60"][i] > 0 and (c - f["moy60"][i]) / f["et60"][i] <= -2 and f["r1"][i] > 0:
        out.append("retour_moyenne")
    return out


def mesures_minute(f: dict[str, np.ndarray], i: int, c: float) -> Mesures:
    """Mesures pour les sorties dynamiques à partir des bougies 1 min (en direct, la photo à la seconde les remplace)."""
    t3, t5 = f["tend3"][i], f["tend5"][i]
    tend = {"3m": "baissière" if t3 < -0.002 else "haussière" if t3 > 0.002 else "plate",
            "5m": "baissière" if t5 < -0.002 else "haussière" if t5 > 0.002 else "plate"} if _ok(t3, t5) else None
    return Mesures(prix=c, r10=_n(f["r1"][i]), r60=_n(f["r1"][i]), r300=_n(f["r5"][i]), sigma=_n(f["sigma"][i]),
                   support=_n(f["lo240"][i]), tendances=tend)


def _n(x: float) -> float | None:
    return None if x != x else float(x)


# ------------------------------------------------------------------ trajectoire d'une position (par unité investie)
def trajectoire(o: np.ndarray, h: np.ndarray, lo: np.ndarray, c: np.ndarray, f: dict[str, np.ndarray], i: int,
                cout_ordre: float, dynamique: bool = True) -> dict[str, Any] | None:
    """Signal à la clôture de i → achat à l'ouverture de i+1 ; sortie : stop (gap compris), sortie dynamique (exécutée à
    l'ouverture suivante), stagnation, durée maximale. Rendement NET (coûts par ordre inclus)."""
    n = len(c)
    if i + 2 >= n:
        return None
    e = o[i + 1]
    sg = f["sigma"][i]
    stop = e * (1 - max(0.008, 2.5 * sg * math.sqrt(15)))
    suivi = SuiviDynamique(e, stop)
    vendre_a = None
    for j in range(i + 1, min(n, i + 1 + DUREE_MAX_MIN)):
        if vendre_a is not None:
            px, raison = o[j], vendre_a
            break
        if lo[j] <= suivi.stop:
            px, raison = min(o[j], suivi.stop), "stop (protection)"
            break
        if j - i >= STAGNATION_MIN and c[j] / e - 1 < cout_ordre:
            px, raison = c[j], "potentiel insuffisant (stagnation)"
            break
        if dynamique:
            d = suivi.evaluer(mesures_minute(f, j, c[j]))
            if d.action == "vendre":
                vendre_a = "retournement confirmé (sortie dynamique)"
    else:
        j = min(n - 1, i + DUREE_MAX_MIN)
        px, raison = c[j], "durée maximale"
    net = (px * (1 - cout_ordre)) / (e * (1 + cout_ordre)) - 1
    return {"i": i, "entree_idx": i + 1, "sortie_idx": j, "entree": e, "sortie": px, "net": net, "raison": raison}


# ------------------------------------------------------------------ apprentissage (sans anticipation)
@dataclass
class Apprentissage:
    """Résultats NETS des signaux passés par (configuration, régime), utilisables seulement après leur sortie."""
    resultats: dict[str, list[float]] = field(default_factory=lambda: defaultdict(list))
    vus: set[str] = field(default_factory=set)          # identifiants déjà comptés : jamais deux fois le même résultat
    enregistrer: Any = None                             # persistance (moteur) : appelée une fois par NOUVEAU résultat

    def ajouter(self, cle: str, net: float, ident: str | None = None, details: dict[str, Any] | None = None) -> bool:
        if ident is not None:
            if ident in self.vus:
                return False
            self.vus.add(ident)
        self.resultats[cle].append(net)
        if self.enregistrer is not None and ident is not None:
            self.enregistrer(ident, cle, net, details or {})
        return True

    def esperance(self, cle: str) -> dict[str, Any]:
        r = self.resultats.get(cle) or []
        n = len(r)
        if n < N_MIN_APPRENTISSAGE:
            return {"n": n, "moyenne": (sum(r) / n) if n else None, "autorise": False,
                    "raison": f"historique insuffisant ({n} < {N_MIN_APPRENTISSAGE} résultats)"}
        m = sum(r) / n
        et = math.sqrt(sum((x - m) ** 2 for x in r) / (n - 1)) / math.sqrt(n)
        ok = m - et > 0
        return {"n": n, "moyenne": m, "borne_basse": m - et, "autorise": ok,
                "raison": "espérance nette positive après coûts" if ok else "espérance nette insuffisante face aux coûts"}


# ------------------------------------------------------------------ portefeuille virtuel (observation)
@dataclass
class PortefeuilleVirtuel:
    capital: float
    especes: float = -1.0
    positions: dict[str, dict[str, Any]] = field(default_factory=dict)
    journal: list[dict[str, Any]] = field(default_factory=list)
    frais_total: float = 0.0
    max_positions: int = 5

    def __post_init__(self) -> None:
        if self.especes < 0:
            self.especes = self.capital

    def valeur(self, prix: dict[str, float]) -> float:
        return self.especes + sum(p["qte"] * prix.get(m, p["entree"]) for m, p in self.positions.items())

    def montant(self, prix: dict[str, float], dist_stop: float) -> float:
        eq = self.valeur(prix)
        m = min(self.especes, eq * 0.25, eq * 0.01 / max(dist_stop, 1e-6))
        return m if m >= MINIMUM_EUR else 0.0

    def acheter(self, mk: str, px: float, montant: float, cout_ordre: float, t: int, info: dict[str, Any]) -> bool:
        if mk in self.positions or len(self.positions) >= self.max_positions or montant < MINIMUM_EUR or montant > self.especes:
            return False                               # pas de doublon, minimum Bitvavo, jamais de découvert
        qte = montant * (1 - cout_ordre) / px
        self.especes -= montant
        self.frais_total += montant * cout_ordre
        self.positions[mk] = {"qte": qte, "entree": px, "montant": montant, "t": t, **info}
        return True

    def vendre(self, mk: str, px: float, cout_ordre: float, t: int, raison: str) -> dict[str, Any] | None:
        p = self.positions.pop(mk, None)
        if p is None:
            return None                                # vente dupliquée impossible
        recu = p["qte"] * px * (1 - cout_ordre)
        self.especes += recu
        self.frais_total += p["qte"] * px * cout_ordre
        r = {"marche": mk, "t_achat": p["t"], "t_vente": t, "entree": p["entree"], "sortie": px,
             "resultat_eur": recu - p["montant"], "rendement": recu / p["montant"] - 1, "raison": raison,
             "configuration": p.get("configuration"), "regime": p.get("regime"),
             # PATCH 14.1 (traçabilité, affichage) : montants EXACTS de l'opération, sans effet sur les décisions
             "montant": p["montant"], "qte": p["qte"], "recu": recu, "frais_achat": p["montant"] * cout_ordre,
             "frais_vente": p["qte"] * px * cout_ordre}
        self.journal = (self.journal + [r])[-500:]
        return r

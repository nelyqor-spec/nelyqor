"""PATCH 15 — évaluation d'une stratégie sur son CYCLE COMPLET : entrée → gestion → sortie → résultat net.

Corrige le défaut statistique de l'ancien moteur, qui estimait l'espérance d'une entrée avec une détention FIXE de
24 bougies alors que les sorties réellement exécutées sont différentes (stop, invalidation, durée maximale).
Le moteur (estimation avant achat) et le laboratoire utilisent CETTE fonction, avec les MÊMES règles opérationnelles :

- signal connu à la clôture de la bougie i ; achat à l'OUVERTURE de i + latence (jamais au prix déjà vu) ;
- stop fixé à l'entrée : clôture du signal − `stop_atr` × ATR (règle du moteur) ; touché -> sortie à
  min(stop, ouverture) (gap traversant), glissement et demi-écart déduits ; stop ET signal de sortie dans la même
  bougie : le stop est supposé (prudent) ;
- invalidation : signal de sortie de la stratégie à la clôture, après `min_hold` bougies -> sortie à l'ouverture suivante ;
- durée maximale de la stratégie -> sortie à l'ouverture suivante ;
- frais taker à l'achat et à la vente, demi-écart et glissement à chaque ordre ;
- RENOUVELLEMENT : après une position, un nouvel achat exige que le signal d'entrée soit d'abord redevenu FAUX puis
  VRAI (configuration renouvelée) — la persistance du signal qui a déclenché l'achat précédent ne suffit jamais. Aucun
  délai arbitraire : un nouveau signal indépendant peut être pris immédiatement.
Les résultats sont des rendements NETS sur le montant engagé (frais d'achat compris).
"""
from __future__ import annotations

import math
from dataclasses import dataclass, replace
from statistics import NormalDist
from typing import Any

import numpy as np
import pandas as pd

from ..features.indicators import atr
from .base import Signals


@dataclass(frozen=True)
class Regles:
    frais: float = 0.0025          # taker Bitvavo, par ordre
    demi_ecart: float = 0.0005     # moitié de l'écart achat/vente, par ordre (remplacé par l'écart réel en direct)
    glissement: float = 0.0010     # par ordre (10 points de base, comme la simulation du moteur)
    latence: int = 1               # bougies entre le signal et l'exécution
    stop_atr: float = 2.5
    min_hold: int = 3
    renouvellement: bool = True
    # PATCH 15 (contre-expertise) : type d'ordre d'ENTRÉE, identique pour le moteur et le laboratoire
    ordre: str = "marche"          # "marche" (ouverture suivante, preneur) ou "limite" (faiseur, si traversé)
    frais_maker: float = 0.0015
    decalage_limite: float = 0.001  # prix limite = clôture du signal × (1 − décalage)
    ttl: int = 2                    # bougies de validité de l'ordre limité, puis annulation
    traverse: float = 0.0002        # rempli seulement si le plus bas passe SOUS le prix d'au moins 0,02 %
    # PATCH 15 (contre-expertise) : méthode de REVENTE. « standard » = règle actuelle du moteur. Les autres sont des
    # variantes de RECHERCHE (laboratoire) : elles ne sont appliquées par le moteur qu'après validation et autorisation.
    sortie: str = "standard"        # standard | suiveur | partiel | sans_invalidation
    suiveur_atr: float = 3.0        # stop suiveur : plus haute clôture depuis l'entrée − k × ATR (relevé à la clôture)
    objectif_r: float = 2.0         # partiel : moitié vendue à entrée + 2 R, stop du reste remonté au prix d'entrée

    def degradees(self) -> Regles:
        """Conditions d'exécution DÉGRADÉES (robustesse) : frais ×1,6, écart ×3, glissement ×3, latence +1."""
        return replace(self, frais=self.frais * 1.6, frais_maker=self.frais_maker * 1.6, demi_ecart=self.demi_ecart * 3,
                       glissement=self.glissement * 3, latence=self.latence + 1)


def simuler(df: pd.DataFrame, sig: Signals, r: Regles, debut: int = 0, fin: int | None = None,
            atr_v: np.ndarray | None = None, compteurs: dict[str, int] | None = None,
            ouvertes: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    """Positions TERMINÉES dont le signal tombe dans [debut, fin). Une seule position à la fois par stratégie.
    `compteurs` (facultatif) reçoit le nombre de signaux et d'ordres limités non remplis ; `ouvertes` (facultatif)
    reçoit la position encore OUVERTE en fin de données (jamais comptée comme terminée, valorisée à part)."""
    o, h, lo = (df[k].to_numpy(dtype=float) for k in ("open", "high", "low"))
    c = df["close"].to_numpy(dtype=float)
    n = len(c) if fin is None else min(fin, len(c))
    a = atr(h, lo, c) if atr_v is None else atr_v
    out: list[dict[str, Any]] = []
    cout_ordre = r.demi_ecart + r.glissement
    arme, i = True, max(0, debut)
    while i < n:
        if not sig.entry[i]:
            arme = True
            i += 1
            continue
        if not arme or not (a[i] == a[i] and a[i] > 0):
            i += 1
            continue
        e = i + r.latence
        if e >= len(c):
            break
        if compteurs is not None:
            compteurs["signaux"] = compteurs.get("signaux", 0) + 1
        frais_e = r.frais
        if r.ordre == "limite":
            lim = c[i] * (1 - r.decalage_limite)
            e = next((k for k in range(i + r.latence, min(len(c), i + r.latence + r.ttl))
                      if lo[k] < lim * (1 - r.traverse)), -1)
            if e < 0:                                       # jamais traversé : ordre annulé, aucun achat
                if compteurs is not None:
                    compteurs["non_remplis"] = compteurs.get("non_remplis", 0) + 1
                i += r.latence + r.ttl
                continue
            px_e, frais_e = lim, r.frais_maker              # faiseur : pas d'écart ni de glissement payé
        else:
            px_e = o[e] * (1 + cout_ordre)
        stop = c[i] - r.stop_atr * a[i]
        risque_r = px_e - stop
        partiel: float | None = None                        # prix net de la moitié vendue à l'objectif (variante)
        plus_haut = c[i]
        sortie, raison, j = None, None, e
        while j < len(c):
            if lo[j] <= stop:
                sortie, raison = min(stop, o[j]) * (1 - cout_ordre), "stop"
                break
            if r.sortie == "partiel" and partiel is None and risque_r > 0 and h[j] >= px_e + r.objectif_r * risque_r:
                cible = px_e + r.objectif_r * risque_r
                partiel = max(cible, o[j]) * (1 - cout_ordre)   # gap favorable : vendu à l'ouverture
                stop = max(stop, px_e)                            # reste protégé au prix d'entrée
            tenue = j - e + 1
            invalide = r.sortie != "sans_invalidation" and tenue >= r.min_hold and sig.exit[j]
            if j + 1 < len(c) and (invalide or tenue >= sig.max_bars):
                raison = "invalidation" if invalide else "durée maximale"
                j += 1
                sortie = o[j] * (1 - cout_ordre)
                break
            if r.sortie == "suiveur" and c[j] == c[j]:
                plus_haut = max(plus_haut, c[j])
                stop = max(stop, plus_haut - r.suiveur_atr * a[i])
            j += 1
        if sortie is None:                                   # position encore ouverte en fin de données : non comptée
            if ouvertes is not None:
                ouvertes.append({"signal": i, "entree": e, "px_entree": float(px_e), "frais_entree": frais_e,
                                 "stop": float(stop)})
            break
        if partiel is not None:                             # moitié à l'objectif, moitié à la sortie finale
            sortie = 0.5 * partiel + 0.5 * sortie
        net = sortie * (1 - r.frais) / (px_e * (1 + frais_e)) - 1
        out.append({"signal": i, "entree": e, "sortie": j, "net": float(net), "raison": raison, "barres": j - e,
                    "brut": float(sortie / px_e - 1), "px_entree": float(px_e), "px_sortie": float(sortie),
                    "frais_entree": frais_e, "ordre": r.ordre})
        # renouvellement : le signal doit être redevenu FAUX au moins une fois depuis le signal précédent
        arme = (not r.renouvellement) or bool((~sig.entry[i + 1:min(j, n - 1) + 1]).any())
        i = j
    return out


def estimer(nets: list[float] | np.ndarray, k: float = 2.0) -> dict[str, Any]:
    """Espérance nette par position, incertitude (erreur type), statistique t et borne basse prudente."""
    x = np.asarray(nets, dtype=float)
    n = len(x)
    if n == 0:
        return {"n": 0, "moyenne": None, "ecart_type": None, "erreur_type": None, "t": None, "borne_basse": None}
    m = float(x.mean())
    sd = float(x.std(ddof=1)) if n > 1 else float("nan")
    se = sd / math.sqrt(n) if n > 1 else float("inf")
    return {"n": n, "moyenne": m, "ecart_type": sd, "erreur_type": se, "t": m / se if se and se == se and se > 0 else None,
            "borne_basse": m - k * se if n > 1 else None,
            "quantiles": {q: float(np.quantile(x, q / 100)) for q in (10, 25, 50, 75, 90)}}


def seuil_tests_multiples(m: int, alpha: float = 0.10) -> float:
    """Seuil t unilatéral corrigé de Bonferroni pour m hypothèses examinées dans le même cycle de décision : avec
    6 stratégies × 40 marchés, une règle sans aucun avantage franchirait un seuil fixe t >= 1 environ une fois sur six."""
    return NormalDist().inv_cdf(1 - alpha / max(1, m))


def horizon(barres: float | None, ms_barre: int) -> str | None:
    """Horizon d'investissement déduit de la durée médiane RÉELLE des cycles simulés (jamais inventé)."""
    if barres is None:
        return None
    h = barres * ms_barre / 3_600_000
    return "court terme" if h < 6 else "moyen terme" if h < 72 else "long terme"

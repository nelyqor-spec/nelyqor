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
    sortie: str = "standard"        # standard | suiveur | partiel | sans_invalidation | suiveur_active | securise
    #                                 | securise_suiveur | suiveur_volatilite | essoufflement | essoufflement_suiveur
    suiveur_atr: float = 3.0        # stop suiveur : plus haute clôture depuis l'entrée − k × ATR (relevé à la clôture)
    objectif_r: float = 2.0         # partiel : moitié vendue à entrée + 2 R, stop du reste remonté au prix d'entrée
    rejeter_stop_franchi: bool = False  # variante labo : pas d'achat à une ouverture déjà sous son stop
    # PATCH 19 — variantes de RECHERCHE de la sécurisation des bénéfices (aucune n'est appliquée par le moteur sans
    # validation et autorisation) ; toutes relèvent le stop à la CLÔTURE (appliqué dès la bougie suivante), jamais baissé :
    #  - « suiveur_active » : stop suiveur (plus haute clôture − suiveur_atr × ATR d'entrée) seulement après un gain
    #    latent d'au moins activation_atr × ATR (évite les sorties sur simples corrections au début de la position) ;
    #  - « securise » : stop porté au prix de revient frais et coûts de sortie compris (résultat net ≈ 0) dès que la
    #    plus haute clôture dépasse l'entrée de securisation_atr × ATR ;
    #  - « securise_suiveur » : les deux.
    activation_atr: float = 1.5
    securisation_atr: float = 1.5
    # PATCH 23 (détection active) — variantes de RECHERCHE supplémentaires (laboratoire uniquement) :
    #  - « suiveur_volatilite » : après un gain latent ≥ activation_atr × ATR d'entrée, stop = plus haute clôture −
    #    suiveur_atr × ATR COURANT (s'élargit quand le marché s'agite, se resserre quand il se calme ; jamais baissé) ;
    #  - « essoufflement » : après ce même gain, vente à l'ouverture suivante dès que la clôture passe sous sa moyenne
    #    exponentielle courte (essoufflement_ema) ET que cette moyenne ne monte plus (élan perdu) ;
    #  - « essoufflement_suiveur » : les deux.
    essoufflement_ema: int = 9
    # PATCH 19 — stop INITIAL (recherche) : « atr » = clôture du signal − stop_atr × ATR (règle du moteur) ; « structure »
    # = plus bas des `structure_n` dernières bougies − 0,5 ATR, borné entre 1 et 4 ATR sous la clôture du signal
    stop_mode: str = "atr"           # | "structure" | "signal" (PATCH 20 : niveau fourni par la stratégie)
    structure_n: int = 10

    def degradees(self) -> Regles:
        """Conditions d'exécution DÉGRADÉES (robustesse) : frais ×1,6, écart ×3, glissement ×3, latence +1."""
        return replace(self, frais=self.frais * 1.6, frais_maker=self.frais_maker * 1.6, demi_ecart=self.demi_ecart * 3,
                       glissement=self.glissement * 3, latence=self.latence + 1)


def simuler(df: pd.DataFrame, sig: Signals, r: Regles, debut: int = 0, fin: int | None = None,
            atr_v: np.ndarray | None = None, compteurs: dict[str, int] | None = None,
            ouvertes: list[dict[str, Any]] | None = None, *,
            entree_min: int | None = None, pas_ms: int | None = None) -> list[dict[str, Any]]:
    """Positions TERMINÉES dont le signal tombe dans [debut, fin). Une seule position à la fois par stratégie.
    `entree_min` borne l'ouverture simulée et le début de la fenêtre limite (indice de bougie).
    `compteurs` (facultatif) reçoit le nombre de signaux et d'ordres limités non remplis ; `ouvertes` (facultatif)
    reçoit la position encore OUVERTE en fin de données (jamais comptée comme terminée, valorisée à part).
    `pas_ms` active au laboratoire les échéances calendaires. Un trou avant un
    achat observable rend l'entrée indéterminée ; en position, il est signalé.
    Aucune bougie ni exécution n'est imputée.
    En option, rejeter l'intention dès que les informations pré-achat
    montrent un stop initial déjà invalidé ; ne pas effacer un stop simplement
    touché après une entrée admissible. Ne modélise pas l'annulation en bourse.
    """
    o, h, lo = (df[k].to_numpy(dtype=float) for k in ("open", "high", "low"))
    c = df["close"].to_numpy(dtype=float)
    ts = None
    pas = pas_ms if pas_ms is not None else 0
    if pas_ms is not None:
        if pas_ms <= 0 or r.latence < 1 or not pd.api.types.is_integer_dtype(df.index.dtype):
            raise ValueError("horloge : pas positif, latence ≥ 1 et index entier en millisecondes requis")
        ts = df.index.to_numpy(dtype=np.int64)
        ecarts = np.diff(ts)
        if ((ecarts <= 0) | (ecarts % pas_ms != 0)).any():
            raise ValueError("horloge : timestamps non croissants ou hors grille")
    n = len(c) if fin is None else min(fin, len(c))
    a = atr(h, lo, c) if atr_v is None else atr_v
    out: list[dict[str, Any]] = []
    cout_ordre = r.demi_ecart + r.glissement
    e_court = (pd.Series(c).ewm(span=r.essoufflement_ema, adjust=False).mean().to_numpy()
               if r.sortie.startswith("essoufflement") else None)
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
        if entree_min is not None:
            e = max(e, entree_min)
        expiration = 0
        attente_reprise = None
        if ts is not None:
            debut_ordre = int(ts[i]) + r.latence * pas
            if entree_min is not None and entree_min < len(c):
                debut_ordre = max(debut_ordre, int(ts[entree_min]))
            e = int(np.searchsorted(ts, debut_ordre))
            if entree_min is not None and entree_min >= len(c):
                break
            if r.ordre == "limite":
                expiration = debut_ordre + r.ttl * pas
                fin_fenetre = int(np.searchsorted(ts, expiration))
                attente_reprise = max(i + 1, fin_fenetre)
        if e >= len(c):
            break
        if compteurs is not None:
            compteurs["signaux"] = compteurs.get("signaux", 0) + 1
        niv = getattr(sig, "stop", None)               # PATCH 20 : stop STRUCTUREL fourni par la stratégie
        stop = stop_initial = stop_depart(c, lo, a, i, r, None if niv is None else float(niv[i]))
        frais_e = r.frais
        entree_ouverture = True
        debut_attente = e
        if r.ordre == "limite":
            lim = c[i] * (1 - r.decalage_limite)
            if r.rejeter_stop_franchi and lim <= stop_initial:
                if compteurs is not None:
                    cle = "refus_stop_avant_entree"
                    compteurs[cle] = compteurs.get(cle, 0) + 1
                arme, i = not r.renouvellement, i + 1
                continue
            seuil_remplissage = lim * (1 - r.traverse)
            inconnu = False
            if ts is None:
                e = next((k for k in range(e, min(len(c), e + r.ttl)) if lo[k] < seuil_remplissage), -1)
            else:
                attendu = debut_ordre
                rempli = -1
                for k in range(e, fin_fenetre):
                    if ts[k] != attendu:
                        break
                    if lo[k] < seuil_remplissage:
                        rempli = k
                        break
                    attendu += pas
                inconnu = rempli < 0 and attendu < expiration
                e = rempli
            if e < 0:
                if compteurs is not None:
                    cle = "entrees_indeterminees" if inconnu else "non_remplis"
                    compteurs[cle] = compteurs.get(cle, 0) + 1
                i = attente_reprise if attente_reprise is not None else i + r.latence + r.ttl
                continue
            # Dans le modèle OHLC, s'il faut attendre le plus bas sous le seuil,
            # l'ordre d'arrivée de ce plus bas et du plus haut est inconnu.
            entree_ouverture = bool(o[e] < seuil_remplissage)
            px_e, frais_e = lim, r.frais_maker              # faiseur : pas d'écart ni de glissement payé
        else:
            if ts is not None and ts[e] != debut_ordre:
                if compteurs is not None:
                    cle = "entrees_indeterminees"
                    compteurs[cle] = compteurs.get(cle, 0) + 1
                i += 1
                continue
            px_e = o[e] * (1 + cout_ordre)
        # Le prix brut est visible à l'ouverture. Les coûts simulés ne
        # doivent pas transformer un signal invalidé en ordre cohérent.
        deja_touche = r.rejeter_stop_franchi and (
            o[e] <= stop_initial or px_e <= stop_initial
            or (r.ordre == "limite" and bool((lo[debut_attente:e] <= stop_initial).any()))
        )
        if deja_touche:
            if compteurs is not None:
                cle = "refus_stop_avant_entree"
                compteurs[cle] = compteurs.get(cle, 0) + 1
            arme, i = not r.renouvellement, max(i + 1, e)
            continue
        fin_tenue = int(ts[e]) + max(1, sig.max_bars) * pas if ts is not None else 0
        risque_r = px_e - stop
        partiel: dict[str, Any] | None = None
        plus_haut = c[i]
        sortie, raison, j = None, None, e
        sortie_ouverture = False
        while j < len(c):
            if ts is not None and ts[j] >= fin_tenue:
                sortie, raison = o[j] * (1 - cout_ordre), "durée maximale"
                sortie_ouverture = True
                break
            if lo[j] <= stop:
                sortie, raison = min(stop, o[j]) * (1 - cout_ordre), "stop"
                sortie_ouverture = bool(o[j] <= stop)
                break
            objectif_admissible = j > e or entree_ouverture
            if (r.sortie == "partiel" and partiel is None and objectif_admissible
                    and risque_r > 0 and h[j] >= px_e + r.objectif_r * risque_r):
                cible = px_e + r.objectif_r * risque_r
                partiel = {"barre": j, "prix": float(max(cible, o[j]) * (1 - cout_ordre)),
                           "fraction": 0.5, "ouverture": bool(o[j] >= cible)}
                stop = max(stop, px_e)                            # reste protégé au prix d'entrée
            tenue = j - e + 1
            invalide = r.sortie != "sans_invalidation" and tenue >= r.min_hold and sig.exit[j]
            duree_atteinte = tenue >= sig.max_bars if ts is None else ts[j] + pas >= fin_tenue
            if j + 1 < len(c) and (invalide or duree_atteinte):
                raison = "invalidation" if invalide else "durée maximale"
                j += 1
                sortie = o[j] * (1 - cout_ordre)
                sortie_ouverture = True
                break
            if (e_court is not None and j + 1 < len(c) and j > e and c[j] == c[j] and tenue >= r.min_hold
                    and max(plus_haut, c[j]) - px_e >= r.activation_atr * a[i]
                    and c[j] < e_court[j] and e_court[j] <= e_court[j - 1]):
                raison = "essoufflement"
                j += 1
                sortie = o[j] * (1 - cout_ordre)
                sortie_ouverture = True
                break
            if r.sortie in ("suiveur_volatilite", "essoufflement_suiveur") and c[j] == c[j] and a[j] == a[j]:
                plus_haut = max(plus_haut, c[j])
                if plus_haut - px_e >= r.activation_atr * a[i]:
                    stop = max(stop, plus_haut - r.suiveur_atr * float(a[j]))
            elif r.sortie == "essoufflement" and c[j] == c[j]:
                plus_haut = max(plus_haut, c[j])
            if r.sortie == "suiveur" and c[j] == c[j]:
                plus_haut = max(plus_haut, c[j])
                stop = max(stop, plus_haut - r.suiveur_atr * a[i])
            elif r.sortie in ("suiveur_active", "securise", "securise_suiveur") and c[j] == c[j]:
                plus_haut = max(plus_haut, c[j])
                stop = stop_securise(stop, px_e, frais_e, plus_haut, float(a[i]), r)
            j += 1
        if sortie is None:                                   # position encore ouverte en fin de données : non comptée
            if ouvertes is not None:
                ouvertes.append({"signal": i, "entree": e, "px_entree": float(px_e), "frais_entree": frais_e,
                                 "stop": float(stop), "stop_initial": float(stop_initial), "partiel": partiel})
                if ts is not None:
                    ouvertes[-1]["trou_donnees"] = bool(ts[-1] - ts[e] > (len(ts)-1-e)*pas)
            break
        px_sortie_reste = float(sortie)
        if partiel is not None:                             # prix moyen pour les statistiques historiques
            fraction = partiel["fraction"]
            sortie = fraction * partiel["prix"] + (1 - fraction) * sortie
        net = sortie * (1 - r.frais) / (px_e * (1 + frais_e)) - 1
        out.append({"signal": i, "entree": e, "sortie": j, "net": float(net), "raison": raison, "barres": j - e,
                    "brut": float(sortie / px_e - 1), "px_entree": float(px_e), "px_sortie": float(sortie),
                    "frais_entree": frais_e, "ordre": r.ordre, "sortie_ouverture": sortie_ouverture,
                    "stop_initial": float(stop_initial),
                    "partiel": partiel, "px_sortie_reste": px_sortie_reste})
        if ts is not None:
            out[-1]["trou_donnees"] = bool(ts[j] - ts[e] > (j-e)*pas)
            out[-1]["duree_ms"] = int(ts[j] - ts[e])
        # renouvellement : le signal doit être redevenu FAUX au moins une fois depuis le signal précédent
        arme = (not r.renouvellement) or bool((~sig.entry[i + 1:min(j, n - 1) + 1]).any())
        i = j
    return out


def stop_depart(c: np.ndarray, lo: np.ndarray, a: np.ndarray, i: int, r: Regles, niveau: float | None = None) -> float:
    """Stop initial connu à la clôture du signal i (aucune donnée future).
    PATCH 20 — « signal » : niveau STRUCTUREL calculé par la stratégie à la clôture de i (sous le niveau retesté, sous
    le balayage…), borné entre 0,5 et 5 ATR sous la clôture ; à défaut (niveau absent ou invalide), stop ATR."""
    if r.stop_mode == "signal" and niveau is not None and niveau == niveau and 0 < niveau < c[i]:
        return float(min(c[i] - 0.5 * a[i], max(c[i] - 5 * a[i], niveau)))
    if r.stop_mode == "structure":
        bas = float(np.nanmin(lo[max(0, i - r.structure_n + 1): i + 1])) - 0.5 * float(a[i])
        return float(min(c[i] - a[i], max(c[i] - 4 * a[i], bas)))
    return float(c[i] - r.stop_atr * a[i])


def prix_de_revient(px_e: float, frais_e: float, r: Regles) -> float:
    """Prix de déclenchement auquel la sortie donne un résultat NET nul : frais d'entrée et de sortie, demi-écart et
    glissement de la vente compris (même formule de résultat que `simuler`)."""
    return px_e * (1 + frais_e) / ((1 - r.frais) * (1 - r.demi_ecart - r.glissement))


def stop_securise(stop: float, px_e: float, frais_e: float, plus_haut: float, atr_entree: float, r: Regles) -> float:
    """PATCH 19 — nouveau stop après la clôture d'une bougie, pour les variantes de sécurisation. Ne baisse JAMAIS."""
    if not (atr_entree > 0):
        return stop
    gain = plus_haut - px_e
    if r.sortie in ("securise", "securise_suiveur") and gain >= r.securisation_atr * atr_entree:
        stop = max(stop, prix_de_revient(px_e, frais_e, r))
    if r.sortie in ("suiveur_active", "securise_suiveur") and gain >= r.activation_atr * atr_entree:
        stop = max(stop, plus_haut - r.suiveur_atr * atr_entree)
    return stop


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

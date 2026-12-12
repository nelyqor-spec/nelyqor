"""PATCH 30 — banc CAUSAL de comparaison des politiques de sortie (mêmes entrées, mêmes frais, mêmes données).

Données : bougies 1 min RÉELLES de Bitvavo (``CandleStore.load_real``), jamais synthétiques en production d'étude.
Les tests unitaires utilisent des séries construites à la main, explicitement.

Causalité (contrôlée par ``tests/test_patch30_securisation.py``) :
- une entrée décidée à la clôture d'une bougie 5 min est exécutée à l'OUVERTURE de la bougie 1 min suivante
  (prix d'ouverture × (1 + glissement + demi-spread), frais d'achat) : aucun objectif ni stop ne peut être atteint
  avant cette exécution, et aucune clôture future ne sert à dimensionner ;
- le seuil de protection en vigueur pendant la minute i est calculé avec l'information jusqu'à la clôture de i − 1
  (plus hauts, σ des bougies 5 min CLÔTURÉES) ;
- ambiguïté intrabougie : la minute i peut toucher le seuil ET un nouveau plus haut ; hypothèse PRUDENTE : le seuil
  est touché d'abord, le nouveau plus haut n'est pris en compte qu'après ; une ouverture sous le seuil (gap) exécute
  à l'ouverture, pas au seuil ;
- le plus haut « vendable » est le plus haut de la minute diminué du demi-spread (le stop se déclenche sur l'offre
  d'achat, pas sur le dernier prix échangé).
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field, replace
from typing import Any

import numpy as np
import pandas as pd

from ..execution.securisation import Regles, distance, prix_equilibre

M1 = 60_000
M5 = 300_000
H1 = 3_600_000


@dataclass(frozen=True)
class Couts:
    frais: float = 0.0025
    glissement: float = 0.001
    demi_spread: float = 0.0005

    @property
    def nom(self) -> str:
        return f"frais {self.frais:.2%} · glissement {self.glissement:.2%} · demi-spread {self.demi_spread:.2%}"


COUTS_NORMAUX = Couts()
COUTS_DEGRADES = Couts(frais=0.0025, glissement=0.003, demi_spread=0.002)


@dataclass(frozen=True)
class Politique:
    nom: str
    securisation: Regles | None = None   # None : règles actuelles (stop initial + durée maximale, aucun relèvement)
    objectif_fixe: float | None = None   # vente à l'objectif (comparateur « vendre dès +2 % »)
    duree_max_min: int = 48 * 60
    k_atr_stop: float = 2.5


@dataclass
class Operation:
    marche: str
    t_entree: int
    prix_entree: float          # prix d'exécution (glissement et demi-spread compris), frais NON compris
    cout_unitaire: float        # prix_entree × (1 + frais)
    t_sortie: int = 0
    prix_sortie: float = 0.0    # prix d'exécution (glissement et demi-spread compris)
    motif: str = ""
    pic_vendable: float = 0.0
    rendement_net: float = 0.0
    gain_max_net: float = 0.0
    abandonne: float = 0.0
    apres_4h_max: float | None = None  # plus haut vendable dans les 4 h suivant la sortie (rétrospectif, jamais décisionnel)
    seuils: list[tuple[int, float]] = field(default_factory=list)


def resample(df1: pd.DataFrame, pas: int) -> pd.DataFrame:
    """Bougies 1 min (index ts ms, open/high/low/close/volume) -> bougies de ``pas`` ms, CLÔTURÉES uniquement,
    indexées par l'heure d'OUVERTURE ; une bougie n'est retenue que si toutes ses minutes existent (aucun trou masqué)."""
    g = (df1.index.to_numpy() // pas) * pas
    agg = df1.groupby(g).agg(open=("open", "first"), high=("high", "max"), low=("low", "min"),
                             close=("close", "last"), volume=("volume", "sum"), n=("close", "size"))
    agg = agg[agg["n"] == pas // M1].drop(columns="n")
    return agg


def entrees_acceleration(df1: pd.DataFrame, lookback: int = 12, var_min: float = 0.005,
                         vol_mult: float = 2.0) -> list[int]:
    """Entrées PRÉ-ENREGISTRÉES (identiques pour toutes les politiques) : à la clôture d'une bougie 5 min, cassure du
    plus haut de clôture des ``lookback`` bougies précédentes, variation ≥ ``var_min`` et volume ≥ ``vol_mult`` × médiane
    des 48 précédentes. Renvoie l'heure d'EXÉCUTION (ouverture de la minute suivant la clôture)."""
    d5 = resample(df1, M5)
    if len(d5) < 60:
        return []
    c, v = d5["close"].to_numpy(float), d5["volume"].to_numpy(float)
    o = d5["open"].to_numpy(float)
    idx = d5.index.to_numpy()
    out = []
    for i in range(48, len(d5)):
        if idx[i] - idx[i - lookback] != lookback * M5:      # continuité : aucun trou dans la fenêtre
            continue
        hi = c[i - lookback:i].max()
        med = float(np.median(v[i - 48:i]))
        if c[i] > hi and c[i] / o[i] - 1 >= var_min and med > 0 and v[i] >= vol_mult * med:
            out.append(int(idx[i] + M5))                     # exécution à l'ouverture de la minute suivante
    return out


def entrees_aleatoires(df1: pd.DataFrame, n: int, graine: int) -> list[int]:
    """Entrées aléatoires (robustesse : la politique de sortie ne doit pas dépendre d'un type d'entrée)."""
    rng = np.random.default_rng(graine)
    ts = df1.index.to_numpy()
    if len(ts) < 3000:
        return []
    choix = rng.choice(np.arange(2000, len(ts) - 10), size=min(n, len(ts) - 2010), replace=False)
    return sorted(int(ts[i]) for i in choix)


def _sigma5(c5: np.ndarray, j: int, n: int = 48) -> float | None:
    """σ des rendements log des ``n`` bougies 5 min CLÔTURÉES d'indices < j."""
    if j < n + 1:
        return None
    x = np.diff(np.log(c5[j - n - 1:j]))
    s = float(np.std(x))
    return s if math.isfinite(s) and s > 0 else None


def _atr1h(d1h: pd.DataFrame, t: int, n: int = 14) -> float | None:
    """ATR 1 h des bougies d'une heure CLÔTURÉES avant ``t``."""
    h = d1h[d1h.index + H1 <= t].tail(n + 1)
    if len(h) < n + 1:
        return None
    hi, lo, cl = h["high"].to_numpy(float), h["low"].to_numpy(float), h["close"].to_numpy(float)
    tr = np.maximum(hi[1:] - lo[1:], np.maximum(abs(hi[1:] - cl[:-1]), abs(lo[1:] - cl[:-1])))
    return float(tr.mean())


_CACHE: dict[tuple[int, int, int], tuple[pd.DataFrame, pd.DataFrame]] = {}


def _agreges(df1: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
    cle = (id(df1), len(df1), int(df1.index[-1]))
    if cle not in _CACHE:
        if len(_CACHE) > 64:
            _CACHE.clear()
        _CACHE[cle] = (resample(df1, M5), resample(df1, H1))
    return _CACHE[cle]


def simuler(df1: pd.DataFrame, marche: str, entrees: list[int], pol: Politique, couts: Couts,
            attente_reentree_min: int = 30, reentrees_max_24h: int = 3, independantes: bool = False) -> list[Operation]:
    """``independantes=True`` : chaque entrée est simulée seule (comparaison des SORTIES sur un ensemble d'entrées
    strictement identique pour toutes les politiques). Sinon : une position à la fois par marché. Une entrée tombant pendant une position ouverte est ignorée ; après une
    sortie, une nouvelle entrée n'est acceptée qu'après ``attente_reentree_min`` minutes et dans la limite de
    ``reentrees_max_24h`` entrées par 24 h glissantes (anti-boucle)."""
    if df1.empty or not entrees:
        return []
    ts = df1.index.to_numpy()
    o, h, lo, c = (df1[k].to_numpy(float) for k in ("open", "high", "low", "close"))
    pos_de = {int(t): i for i, t in enumerate(ts)}
    d5, d1h = _agreges(df1)
    t5, c5 = d5.index.to_numpy(), d5["close"].to_numpy(float)
    ops: list[Operation] = []
    libre_a = -1
    historique_entrees: list[int] = []
    for te in entrees:
        i0 = pos_de.get(int(te))
        if i0 is None or (not independantes and te < libre_a):
            continue
        historique_entrees = [x for x in historique_entrees if x > te - 24 * H1]
        if not independantes and len(historique_entrees) >= reentrees_max_24h:
            continue
        atr = _atr1h(d1h, te)
        if atr is None or atr <= 0:
            continue
        px_e = o[i0] * (1 + couts.glissement + couts.demi_spread)
        op = Operation(marche, int(te), px_e, px_e * (1 + couts.frais))
        stop_init = px_e - pol.k_atr_stop * atr
        stop = stop_init
        etat_pic = px_e * (1 - couts.demi_spread)   # sommet vendable connu (aucun avant l'exécution)
        active = False
        gain_max = 0.0
        regles = replace(pol.securisation, frais=couts.frais, glissement=couts.glissement) if pol.securisation else None
        fin = None
        for i in range(i0, len(ts)):
            if i > i0 and ts[i] - ts[i - 1] != M1:
                # trou de données : position conservée, aucun prix inventé ; le seuil s'applique à la reprise (gap)
                pass
            # 1) exécutions pendant la minute i, avec le seuil fixé à la clôture de i − 1
            o_b = o[i] * (1 - couts.demi_spread)
            l_b = lo[i] * (1 - couts.demi_spread)
            h_b = h[i] * (1 - couts.demi_spread)
            if l_b <= stop:
                px = min(o_b, stop) * (1 - couts.glissement)
                fin = (i, px, "seuil de sécurisation franchi" if active and stop > stop_init else "stop initial")
                break
            if pol.objectif_fixe is not None and h_b >= px_e * (1 + pol.objectif_fixe):
                px = max(o_b, px_e * (1 + pol.objectif_fixe)) * (1 - couts.glissement)
                fin = (i, px, "objectif atteint")
                break
            if (ts[i] - te) // M1 >= pol.duree_max_min:
                fin = (i, c[i] * (1 - couts.demi_spread - couts.glissement), "durée maximale")
                break
            # 2) clôture de i : mise à jour causale (effective à i + 1)
            etat_pic = max(etat_pic, h_b)
            gain_max = max(gain_max, etat_pic * (1 - couts.glissement) * (1 - couts.frais) / op.cout_unitaire - 1)
            if regles is not None:
                g_pic = etat_pic / px_e - 1
                if g_pic >= regles.activation:
                    active = True
                if active:
                    j5 = int(np.searchsorted(t5, ts[i] + M1 - M5, side="right"))   # 5 min clôturées à la fin de i
                    s = _sigma5(c5, j5)
                    d = distance(regles, g_pic, s, 2 * couts.demi_spread)
                    voulu = max(etat_pic * (1 - d), prix_equilibre(op.cout_unitaire, regles))
                    voulu = min(voulu, c[i] * (1 - couts.demi_spread) * (1 - regles.marge_prix))
                    if voulu > stop:
                        stop = voulu
                        op.seuils.append((int(ts[i]), float(stop)))
        if fin is None:
            break                                            # fin des données : position non clôturée, exclue
        i, px, motif = fin
        op.t_sortie, op.prix_sortie, op.motif = int(ts[i]), float(px), motif
        op.pic_vendable = float(max(etat_pic, h[i] * (1 - couts.demi_spread)))
        op.rendement_net = px * (1 - couts.frais) / op.cout_unitaire - 1
        op.gain_max_net = max(gain_max, op.rendement_net)
        op.abandonne = op.gain_max_net - op.rendement_net
        k = int(np.searchsorted(ts, ts[i] + 4 * H1, side="right"))
        if k > i + 1:
            op.apres_4h_max = float(h[i + 1:k].max() * (1 - couts.demi_spread))
        ops.append(op)
        historique_entrees.append(int(te))
        libre_a = op.t_sortie + attente_reentree_min * M1
    return ops


def synthese(ops: list[Operation], mise_eur: float) -> dict[str, Any]:
    """Résultats NETS (frais, glissement, demi-spread) pour une mise fixe par opération."""
    if not ops:
        return {"operations": 0}
    r = np.array([x.rendement_net for x in ops])
    pnl = r * mise_eur
    ordre = np.argsort([x.t_sortie for x in ops])
    cum = np.cumsum(pnl[ordre])
    dd = float((np.maximum.accumulate(np.concatenate([[0.0], cum])) - np.concatenate([[0.0], cum])).max())
    prem = [x for x in ops if x.rendement_net > 0 and x.apres_4h_max is not None
            and x.apres_4h_max >= x.prix_sortie * 1.03]
    frais = sum(mise_eur * 0.0025 * (1 + (1 + x.rendement_net)) for x in ops)
    motifs: dict[str, int] = {}
    for x in ops:
        motifs[x.motif] = motifs.get(x.motif, 0) + 1
    n = len(r)
    sd = float(r.std(ddof=1)) if n > 1 else 0.0
    return {"operations": n, "rendement_net_moyen": round(float(r.mean()), 6),
            "t": round(float(r.mean()) / (sd / math.sqrt(n)), 2) if sd > 0 else None,
            "part_gagnante": round(float((r > 0).mean()), 4), "resultat_net_eur": round(float(pnl.sum()), 2),
            "pertes_eur": round(float(pnl[pnl < 0].sum()), 2), "gains_eur": round(float(pnl[pnl > 0].sum()), 2),
            "frais_eur_approx": round(frais, 2), "drawdown_max_eur": round(dd, 2),
            "gain_abandonne_moyen": round(float(np.mean([x.abandonne for x in ops])), 6),
            "gain_max_moyen": round(float(np.mean([x.gain_max_net for x in ops])), 6),
            "ventes_premat_3pct_4h": len(prem), "duree_moyenne_min": round(float(np.mean(
                [(x.t_sortie - x.t_entree) / M1 for x in ops])), 1), "motifs": motifs}


def politiques_grille() -> list[Politique]:
    """Grille PRÉ-ENREGISTRÉE (choisie avant de voir les données de validation)."""
    pols = [Politique("actuelle (stop initial, aucun relèvement)"),
            Politique("objectif fixe +2 %", objectif_fixe=0.02)]
    for act in (0.01, 0.02):
        pols += [Politique(f"fixe 1 % · act {act:.0%}", Regles("fixe", act, ecart_fixe=0.01)),
                 Politique(f"fixe 2 % · act {act:.0%}", Regles("fixe", act, ecart_fixe=0.02)),
                 Politique(f"proportionnel 50 % · act {act:.0%}", Regles("proportionnel", act, part_gardee=0.5)),
                 Politique(f"proportionnel 70 % · act {act:.0%}", Regles("proportionnel", act, part_gardee=0.7)),
                 Politique(f"volatilité 3σ · act {act:.0%}", Regles("volatilite", act, k_vol=3.0)),
                 Politique(f"volatilité 5σ · act {act:.0%}", Regles("volatilite", act, k_vol=5.0)),
                 Politique(f"paliers 1 pt · act {act:.0%}", Regles("paliers", act)),
                 Politique(f"hybride 3σ · act {act:.0%}", Regles("hybride", act, k_vol=3.0)),
                 Politique(f"hybride 5σ · act {act:.0%}", Regles("hybride", act, k_vol=5.0))]
    return pols

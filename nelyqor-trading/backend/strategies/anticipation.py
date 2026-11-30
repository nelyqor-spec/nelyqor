"""Correction complémentaire du PATCH 14 — ANTICIPATION des points d'entrée (OBSERVATION SEULEMENT).

Trois méthodes d'entrée INDÉPENDANTES, fixées à l'avance (aucune recherche de paramètres), évaluées à la SECONDE à partir
des transactions publiques (prix, quantité, côté de l'agresseur) — sans attendre la clôture d'une bougie :

- « anticipee »     : accumulation d'acheteurs AVANT l'accélération principale (pression acheteuse >= 65 % sur 30 s,
                      cadence des transactions >= 2× la normale, volume de la minute >= 2× la normale, prix au contact ou
                      au-dessus de la résistance des 30 dernières minutes, élan 60 s naissant entre +0,2 % et +1 %,
                      hausse sur 5 min <= 3 %) ;
- « acceleration »  : début d'une accélération CONFIRMÉE (élan 60 s entre +1 % et +3 %, franchissement de la résistance,
                      pression >= 60 %, cadence >= 2×, volume >= 3×, hausse sur 5 min <= 6 % : jamais un mouvement épuisé) ;
- « repli_reprise » : premier REPLI suivi d'une reprise (impulsion >= 5 % dans les 30 dernières minutes, repli de 30 à
                      65 % de l'impulsion, reprise >= +1 % depuis le creux et +0,3 % sur 30 s avec pression >= 60 %, prix
                      encore >= 2 % sous le sommet : pas d'achat au sommet).

Mêmes sorties pour les trois (comparaison équitable) : stop initial selon la volatilité réelle (2,5 σ de la minute, entre
1,5 % et 8 %), stop suiveur 3 σ dès +1,5 %, vente de la moitié à +4 % puis stop au prix d'entrée + frais, durée maximale
2 h, pause de 15 min après une sortie. Frais 0,25 % par ordre, glissement 0,5 % par ordre, exécution à la PREMIÈRE
transaction réelle survenue au moins 2 s après la décision (aucune anticipation de l'information).

Taille : risque par opération 0,5 % du capital (distance au stop + coûts), plafond 5 %, multipliée par la confiance
statistique — NULLE tant qu'aucune méthode n'est validée : ces signaux restent en OBSERVATION, ne passent aucun ordre,
ne touchent ni le portefeuille fictif ni le réel, et ne modifient aucune stratégie active.
"""
from __future__ import annotations

import math
import uuid
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import numpy as np
import pandas as pd

METHODES = ("anticipee", "acceleration", "repli_reprise")
FRAIS, GLISS = 0.0025, 0.005
SUIVEUR_MIN, PARTIEL, DUREE_MAX_S, PAUSE_S, LATENCE_S = 0.015, 0.04, 7200, 900, 2
RISQUE_PAR_OPERATION, PLAFOND = 0.005, 0.05
HISTO_S = 1800                       # 30 min d'historique à la seconde nécessaires à une décision


# ------------------------------------------------------------------ agrégats par seconde (O(1) par transaction)
def ajouter(secs: deque[list[float]], ts: int, px: float, q: float, cote: str | None) -> None:
    """secs : [s, ouverture, haut, bas, dernier, achats EUR, ventes EUR, nombre]. Transaction plus ancienne que la
    dernière seconde : ignorée (jamais réécrite)."""
    if px <= 0 or q <= 0:
        return
    s = ts // 1000
    if not secs or secs[-1][0] < s:
        secs.append([s, px, px, px, px, 0.0, 0.0, 0.0])
    elif secs[-1][0] > s:
        return
    r = secs[-1]
    r[2], r[3], r[4] = max(r[2], px), min(r[3], px), px
    if cote == "buy":
        r[5] += px * q
    elif cote == "sell":
        r[6] += px * q
    r[7] += 1


def grille(secs: list[list[float]], debut_s: int, fin_s: int) -> dict[str, np.ndarray]:
    """Grille dense à la seconde [debut_s, fin_s] ; prix propagé depuis la dernière transaction (NaN avant la première)."""
    n = fin_s - debut_s + 1
    g = {k: np.full(n, np.nan) for k in ("ouv", "haut", "bas", "px")}
    for k in ("ach", "ven", "nb"):
        g[k] = np.zeros(n)
    for s, o, h, lo, c, a, v, nb in secs:
        i = int(s) - debut_s
        if 0 <= i < n:
            g["ouv"][i], g["haut"][i], g["bas"][i], g["px"][i], g["ach"][i], g["ven"][i], g["nb"][i] = o, h, lo, c, a, v, nb
    px = g["px"]
    idx = np.where(np.isnan(px), 0, np.arange(n))
    np.maximum.accumulate(idx, out=idx)
    g["px"] = px[idx]
    return g


def _somme(x: np.ndarray, k: int) -> np.ndarray:
    c = np.concatenate(([0.0], np.cumsum(x)))
    out = np.full(len(x), np.nan)
    if len(x) >= k:
        out[k - 1:] = c[k:] - c[:-k]
    return out


def _decal(x: np.ndarray, k: int) -> np.ndarray:
    out = np.full(len(x), np.nan)
    if len(x) > k:
        out[k:] = x[:-k]
    return out


def caracteristiques(g: dict[str, np.ndarray]) -> dict[str, np.ndarray]:
    """Caractéristiques à la seconde i, calculées UNIQUEMENT avec les secondes <= i."""
    px = g["px"]
    hautf = np.where(np.isnan(g["haut"]), px, g["haut"])
    with np.errstate(divide="ignore", invalid="ignore"):
        f = {f"r{k}": px / _decal(px, k) - 1 for k in (10, 30, 60, 300)}
        a30, v30 = _somme(g["ach"], 30), _somme(g["ven"], 30)
        f["pression"] = np.where(a30 + v30 > 0, a30 / (a30 + v30), np.nan)
        n30, n300 = _somme(g["nb"], 30), _somme(g["nb"], 300)
        f["afflux"] = np.where(n300 >= 10, (n30 / 30) / (n300 / 300), np.nan)
        e = g["ach"] + g["ven"]
        e60, e1800 = _somme(e, 60), _somme(e, HISTO_S)
        base = (e1800 - e60) / 29
        f["volrel"] = np.where(base > 0, e60 / base, np.nan)
    f["resistance"] = pd.Series(hautf).rolling(HISTO_S - 60, min_periods=600).max().shift(60).to_numpy()
    f["sigma"] = pd.Series(f["r60"]).rolling(HISTO_S, min_periods=600).std().to_numpy()
    f["n30"] = n30
    return f


def _repli_reprise(g: dict[str, np.ndarray], i: int) -> bool:
    px = g["px"]
    w0 = i - HISTO_S
    h = np.where(np.isnan(g["haut"][w0:i + 1]), px[w0:i + 1], g["haut"][w0:i + 1])
    b = np.where(np.isnan(g["bas"][w0:i + 1]), px[w0:i + 1], g["bas"][w0:i + 1])
    j = int(np.nanargmax(h))
    H = h[j]
    lo, P = np.nanmin(b[:j + 1]), np.nanmin(b[j:])
    if not (H >= lo * 1.05 and H > lo):
        return False
    retr = (H - P) / (H - lo)
    return 0.30 <= retr <= 0.65 and px[i] >= P * 1.01 and px[i] <= H * 0.98


def signaux(g: dict[str, np.ndarray], f: dict[str, np.ndarray]) -> dict[str, np.ndarray]:
    """Booléens par seconde pour chaque méthode (secondes avec au moins 5 transactions sur 30 s)."""
    px = g["px"]
    with np.errstate(invalid="ignore"):
        actif = (f["n30"] >= 5) & ~np.isnan(f["resistance"]) & ~np.isnan(f["sigma"])
        out = {
            "anticipee": actif & (f["pression"] >= 0.65) & (f["afflux"] >= 2) & (f["volrel"] >= 2) & (f["r60"] >= 0.002)
            & (f["r60"] < 0.01) & (f["r10"] > 0) & (f["r300"] >= 0) & (f["r300"] <= 0.03) & (px >= f["resistance"] * 0.995),
            "acceleration": actif & (f["r60"] >= 0.01) & (f["r60"] <= 0.03) & (f["r10"] > 0) & (f["pression"] >= 0.6)
            & (f["afflux"] >= 2) & (f["volrel"] >= 3) & (px > f["resistance"]) & (f["r300"] <= 0.06),
        }
        pre = actif & (f["r30"] > 0.003) & (f["pression"] >= 0.6)
    rr = np.zeros(len(px), dtype=bool)
    for i in np.flatnonzero(pre):
        if i >= HISTO_S:
            rr[i] = _repli_reprise(g, int(i))
    out["repli_reprise"] = rr
    return out


# ------------------------------------------------------------------ position virtuelle (règles de sortie communes)
@dataclass
class PositionVirt:
    methode: str
    marche: str
    e: float
    stop: float
    suiveur: float
    t_s: int
    id: str = field(default_factory=lambda: uuid.uuid4().hex)
    pic: float = 0.0
    partiel: bool = False
    q: float = 1.0
    recu: float = 0.0

    @classmethod
    def ouvrir(cls, methode: str, marche: str, px_exec: float, sigma: float, t_s: int) -> PositionVirt:
        e = px_exec * (1 + GLISS)
        s = sigma if sigma == sigma and sigma > 0 else 0.0
        return cls(methode, marche, e, e * (1 - min(0.08, max(SUIVEUR_MIN, 2.5 * s))), min(0.08, max(SUIVEUR_MIN, 3 * s)),
                   t_s, pic=e)

    def fraction_capital(self, confiance: float) -> float:
        """Part du capital : risque 0,5 % / (distance au stop + coûts), plafonnée à 5 %, × confiance (0 à 1)."""
        risque = (self.e - self.stop) / self.e + 2 * (FRAIS + GLISS)
        return min(PLAFOND, RISQUE_PAR_OPERATION / risque) * max(0.0, min(1.0, confiance))

    def seconde(self, s: int, ouv: float, haut: float, bas: float, der: float) -> tuple[float, str, bool] | None:
        """Une seconde CLÔTURÉE avec transactions. Le stop est testé AVANT la mise à jour du plus haut (prudent)."""
        if bas <= self.stop:
            return min(ouv, self.stop) * (1 - GLISS), "stop", ouv < self.stop
        if s - self.t_s >= DUREE_MAX_S:
            return der * (1 - GLISS), "durée maximale", False
        self.pic = max(self.pic, haut)
        if self.pic > self.e * (1 + SUIVEUR_MIN):
            self.stop = max(self.stop, self.pic * (1 - self.suiveur))
        if not self.partiel and haut >= self.e * (1 + PARTIEL):
            self.recu += 0.5 * self.e * (1 + PARTIEL) * (1 - GLISS) * (1 - FRAIS)
            self.q, self.partiel = 0.5, True
            self.stop = max(self.stop, self.e * (1 + 2 * FRAIS))
        return None

    def net(self, sortie: float) -> float:
        return (self.recu + self.q * sortie * (1 - FRAIS)) / (self.e * (1 + FRAIS)) - 1

    def brut(self, sortie: float) -> float:
        return (self.recu / (1 - GLISS) / (1 - FRAIS) + self.q * sortie / (1 - GLISS)) / (self.e / (1 + GLISS)) - 1


# ------------------------------------------------------------------ simulation historique (étude)
def simuler(g: dict[str, np.ndarray], f: dict[str, np.ndarray], sig: np.ndarray, methode: str, marche: str,
            debut_s: int) -> list[dict[str, Any]]:
    """Rejoue une méthode sur une grille historique. Diagnostics : avance dans le mouvement (0 = avant la hausse,
    1 = au sommet), achat au sommet, potentiel maximal (MFE 60 min), faux signal, retournement brutal, sortie
    prématurée, part des coûts."""
    ops: list[dict[str, Any]] = []
    n = len(g["px"])
    avec = g["nb"] > 0
    i = HISTO_S
    while True:
        cand = np.flatnonzero(sig[i:])
        if not len(cand):
            break
        i = i + int(cand[0])
        k = i + LATENCE_S
        while k < n and not avec[k]:
            k += 1
        if k >= n - 1:
            break
        pos = PositionVirt.ouvrir(methode, marche, float(g["ouv"][k]), float(f["sigma"][i]), debut_s + k)
        stop0, frac = pos.stop, pos.fraction_capital(1.0)   # taille fixée À L'ENTRÉE
        fin = None
        for j in range(k + 1, n):
            if avec[j]:
                fin = pos.seconde(debut_s + j, g["ouv"][j], g["haut"][j], g["bas"][j], g["px"][j])
                if fin is not None:
                    break
        if fin is None:
            break                                   # fin des données : opération non close, ignorée
        sortie, raison, brutal = fin
        apres = g["haut"][j + 1:j + 3601]
        pot = g["haut"][k:k + 3601]
        avant = g["bas"][max(0, i - HISTO_S):i + 1]
        hmax, bmin = np.nanmax(pot), np.nanmin(avant)
        e_brut = pos.e / (1 + GLISS)
        net = pos.net(sortie)
        ops.append({"t": (debut_s + k) * 1000, "marche": marche, "net": net, "brut": pos.brut(sortie),
                    "duree_s": j - k, "faux": raison == "stop" and j - k <= 300 and net < 0, "brutal": brutal,
                    "prematuree": bool(np.any(apres >= sortie * 1.05)),
                    "au_sommet": bool(hmax <= e_brut * 1.005),
                    "avance": float((e_brut - bmin) / (hmax - bmin)) if hmax > bmin else 1.0,
                    "mfe": float(hmax / pos.e - 1), "fraction": frac,
                    "stop_dist": (pos.e - stop0) / pos.e})
        i = j + PAUSE_S
        if i >= n:
            break
    return ops


# ------------------------------------------------------------------ observation prospective (moteur, aucun ordre)
@dataclass
class ObservateurAnticipation:
    """Applique les trois méthodes chaque seconde aux marchés sous surveillance renforcée, en exécution VIRTUELLE
    (première transaction réelle >= 2 s après la décision, frais et glissement). Aucun ordre, aucun portefeuille."""
    journal: Callable[[dict[str, Any]], None]
    secs: dict[str, deque[list[float]]] = field(default_factory=dict)
    positions: dict[tuple[str, str], PositionVirt] = field(default_factory=dict)
    attente: dict[tuple[str, str], tuple[int, float]] = field(default_factory=dict)   # décision -> (seconde, sigma)
    pause: dict[tuple[str, str], int] = field(default_factory=dict)
    clos: list[dict[str, Any]] = field(default_factory=list)
    vu_s: dict[str, int] = field(default_factory=dict)

    def transaction(self, mk: str, ts: int, px: float, q: float, cote: str | None) -> None:
        ajouter(self.secs.setdefault(mk, deque(maxlen=HISTO_S + 120)), ts, px, q, cote)

    def seconde(self, now_ms: int, marches: list[str] | set[str] | dict[str, Any]) -> None:
        fin_s = now_ms // 1000 - 1                     # dernière seconde CLÔTURÉE
        for mk in list(self.secs):
            if mk not in marches and not any(c[1] == mk for c in self.positions):
                self.secs.pop(mk, None)
        for mk in marches:
            d = self.secs.get(mk)
            if not d or self.vu_s.get(mk, 0) >= fin_s:
                continue
            nouvelles = [r for r in d if self.vu_s.get(mk, 0) < r[0] <= fin_s]
            self.vu_s[mk] = fin_s
            for r in nouvelles:
                self._gerer(mk, r)
            if not nouvelles or fin_s - d[0][0] < HISTO_S:
                continue
            g = grille([r for r in d if r[0] <= fin_s], fin_s - HISTO_S - 60, fin_s)
            f = caracteristiques(g)
            sg = signaux(g, f)
            for m in METHODES:
                cle = (m, mk)
                if sg[m][-1] and cle not in self.positions and cle not in self.attente and fin_s >= self.pause.get(cle, 0):
                    self.attente[cle] = (fin_s, float(f["sigma"][-1]))
                    self.journal({"id": uuid.uuid4().hex, "ts": now_ms, "marche": mk, "origine": f"anticipation/{m}",
                                  "statut": "signal_observe", "mode": "observation", "score": None,
                                  "conditions": {k: _f(f[k][-1]) for k in ("r10", "r60", "r300", "pression", "afflux",
                                                                           "volrel", "resistance", "sigma")},
                                  "raisons": [f"méthode « {m} » (observation seulement, aucun ordre)"]})

    def _gerer(self, mk: str, r: list[float]) -> None:
        s, o, h, lo, c = int(r[0]), r[1], r[2], r[3], r[4]
        for m in METHODES:
            cle = (m, mk)
            if cle in self.attente and s >= self.attente[cle][0] + LATENCE_S:
                _, sigma = self.attente.pop(cle)
                self.positions[cle] = PositionVirt.ouvrir(m, mk, o, sigma, s)
                continue
            pos = self.positions.get(cle)
            if pos is None:
                continue
            fin = pos.seconde(s, o, h, lo, c)
            if fin is None:
                continue
            sortie, raison, brutal = fin
            self.positions.pop(cle)
            self.pause[cle] = s + PAUSE_S
            net = pos.net(sortie)
            c_ = {"id": pos.id, "methode": m, "marche": mk, "entree": pos.e, "sortie": sortie, "rendement": net,
                  "duree_s": s - pos.t_s, "raison": raison, "brutal": brutal}
            self.clos = (self.clos + [c_])[-500:]
            self.journal({"id": pos.id, "ts": pos.t_s * 1000, "marche": mk, "origine": f"anticipation/{m}",
                          "statut": "close", "mode": "observation", "score": None, "conditions": {},
                          "raisons": [raison], "prix_entree": pos.e, "prix_sortie": sortie, "quantite": None,
                          "resultat_eur": None, "execution": {"virtuelle": True, "rendement_net": net,
                                                              "duree_s": s - pos.t_s}})

    def etat(self) -> dict[str, Any]:
        out: dict[str, Any] = {"note": "observation seulement : aucune méthode validée, taille réelle nulle"}
        for m in METHODES:
            r = [c["rendement"] for c in self.clos if c["methode"] == m]
            out[m] = {"operations": len(r), "gagnantes": sum(1 for x in r if x > 0),
                      "rendement_net_moyen": round(sum(r) / len(r), 5) if r else None,
                      "ouvertes": sum(1 for c in self.positions if c[0] == m)}
        return out


def _f(x: Any) -> float | None:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(v) else round(v, 6)

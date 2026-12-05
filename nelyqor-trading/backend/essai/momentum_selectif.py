"""PATCH 16 — momentum relatif SÉLECTIF multi-horizons (« MS »). Laboratoire uniquement.

Pourquoi une nouvelle forme : la version mécanique R11/R16 (signal 1 h, détention 1 h, décision toutes les 75 min)
a échoué en CI (médiane négative dès 0 pb, 120–200 achats par bloc de 14 jours, pas meilleure que le hasard apparié).
M1 et M2 restent des RÉFÉRENCES expérimentales (``momentum_relatif.py``), non modifiées.

Principe (une seule implémentation, utilisée par l'étude ET par le moteur d'essai) :
- pour chaque crypto, à la clôture d'une bougie 15 min et avec les seules bougies CLÔTURÉES :
  z_h = rendement log sur l'horizon h / (σ 15 min sur 7 jours × √(barres de h)) pour h ∈ horizons (1 h, 4 h, 12 h,
  24 h par défaut) ; z relatif = z − médiane transversale (actifs admissibles du même instant) ;
- score S = moyenne des z relatifs ; accord A = nombre d'horizons dont le z relatif est > 0 (pas d'unanimité) ;
- ENTRÉE (sélective) : premier rang par S, S ≥ seuil d'entrée, A ≥ accord minimal, rendement 24 h propre > 0 ;
  départage des égalités exactes : abstention (jamais l'ordre alphabétique) ;
- MAINTIEN tant que le potentiel reste : S ≥ seuil de maintien ET A ≥ accord de maintien (hystérésis) ET détention
  < durée maximale ; sinon sortie. Stop de protection à −k·σ·√16 du prix d'entrée (jamais abaissé) ;
- après une sortie, délai de carence avant toute nouvelle entrée (réduction des transactions inutiles).
Données manquantes : trou = NaN ; un actif dont une valeur nécessaire manque est inadmissible à cet instant."""
from __future__ import annotations

import warnings
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

import numpy as np
import pandas as pd

BARRES_JOUR = 96


@dataclass(frozen=True)
class ParamsMS:
    horizons: tuple[int, ...] = (4, 16, 48, 96)   # en barres de 15 min : 1 h, 4 h, 12 h, 24 h
    fenetre_vol: int = 7 * BARRES_JOUR
    seuil_entree: float = 1.0
    accord_entree: int = 3
    seuil_maintien: float = 0.0
    accord_maintien: int = 2
    detention_max: int = 2 * BARRES_JOUR           # 48 h
    carence: int = 4                               # 1 h sans nouvelle entrée après une sortie
    k_stop: float = 3.0

    @property
    def calib(self) -> int:
        return max(self.fenetre_vol, max(self.horizons)) + 1


def scores(logp: np.ndarray, i: int, p: ParamsMS) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Scores à l'instant i (bougie i CLÔTURÉE, rien après i). ``logp`` : T × N (log des clôtures, NaN = trou).
    Retour : S, A, rendement 24 h propre, σ par barre ; NaN = inadmissible."""
    n = logp.shape[1]
    nan = np.full(n, np.nan)
    if i < p.calib - 1:
        return nan, nan, nan, nan
    fen = logp[i - p.fenetre_vol: i + 1]
    r1 = np.diff(fen, axis=0)
    ok = np.isfinite(r1).all(axis=0)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        sig = np.where(ok, np.nanstd(r1, axis=0, ddof=1), np.nan)
    sig = np.where(sig > 1e-12, sig, np.nan)
    zs = []
    for h in p.horizons:
        r = logp[i] - logp[i - h]
        zs.append(r / (sig * np.sqrt(h)))
    z = np.vstack(zs)                                   # H × N
    adm = np.isfinite(z).all(axis=0)
    if adm.sum() < 3:
        return nan, nan, nan, nan
    z = np.where(adm, z, np.nan)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        zr = z - np.nanmedian(z, axis=1, keepdims=True)
        S = np.where(adm, np.nanmean(zr, axis=0), np.nan)
    A = np.where(adm, (zr > 0).sum(axis=0).astype(float), np.nan)
    r24 = logp[i] - logp[i - BARRES_JOUR] if i >= BARRES_JOUR else nan
    return S, A, np.where(adm, r24, np.nan), sig


def scores_tous(logp: np.ndarray, p: ParamsMS) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Version vectorisée de ``scores`` pour tous les instants (identique, testé) : ligne i = scores(logp, i, p)."""
    T, n = logp.shape
    r1 = pd.DataFrame(np.diff(logp, axis=0))
    roll = r1.rolling(p.fenetre_vol, min_periods=p.fenetre_vol).std(ddof=1).to_numpy()
    sig = np.full((T, n), np.nan)
    sig[1:] = roll
    sig = np.where(sig > 1e-12, sig, np.nan)
    zs = []
    for h in p.horizons:
        r = np.full((T, n), np.nan)
        r[h:] = logp[h:] - logp[:-h]
        zs.append(r / (sig * np.sqrt(h)))
    z = np.stack(zs)                                     # H × T × N
    adm = np.isfinite(z).all(axis=0)
    adm[: p.calib - 1] = False
    adm[adm.sum(axis=1) < 3] = False
    z = np.where(adm[None], z, np.nan)
    with warnings.catch_warnings():                  # lignes entièrement NaN : résultat NaN voulu
        warnings.simplefilter("ignore", RuntimeWarning)
        zr = z - np.nanmedian(z, axis=2, keepdims=True)
        S = np.where(adm, np.nanmean(zr, axis=0), np.nan)
    A = np.where(adm, (zr > 0).sum(axis=0).astype(float), np.nan)
    r24 = np.full((T, n), np.nan)
    r24[BARRES_JOUR:] = logp[BARRES_JOUR:] - logp[:-BARRES_JOUR]
    return S, A, np.where(adm, r24, np.nan), sig


def choix_entree(S: np.ndarray, A: np.ndarray, r24: np.ndarray, p: ParamsMS) -> int | None:
    if not np.isfinite(S).any():
        return None
    j = int(np.nanargmax(S))
    meilleurs = np.flatnonzero(S == S[j])
    if len(meilleurs) > 1:
        return None                                    # égalité exacte en tête : abstention
    if S[j] >= p.seuil_entree and A[j] >= p.accord_entree and r24[j] > 0:
        return j
    return None


def maintenir(S: np.ndarray, A: np.ndarray, j: int, p: ParamsMS) -> bool:
    return bool(np.isfinite(S[j]) and S[j] >= p.seuil_maintien and A[j] >= p.accord_maintien)


@dataclass
class Transaction:
    actif: int
    decision_entree: int
    entree: int            # indice d'exécution (bougie suivante)
    decision_sortie: int
    sortie: int
    brut_log: float
    motif: str


def simuler(closes: pd.DataFrame, p: ParamsMS, debut: int = 0, fin: int | None = None,
            pre: tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray] | None = None) -> list[Transaction]:
    """Transactions MS sur ``closes`` (T × N). Décision à la clôture de i, exécution à la clôture de i+1 (délai
    d'une barre). Rendement BRUT (avant frais) en log. Une position au plus. Les transactions démarrent dans
    [debut, fin) ; une transaction ouverte à ``fin`` est clôturée à la première clôture disponible après ``fin``."""
    logp = np.log(closes.to_numpy(float))
    S_, A_, R_, G_ = pre if pre is not None else scores_tous(logp, p)
    T = len(closes) if fin is None else min(fin, len(closes))
    out: list[Transaction] = []
    tenu: int | None = None
    d_e = e = 0
    px_e = stop = 0.0
    libre_des = debut
    i = max(debut, p.calib - 1)
    while i < T - 1:
        if tenu is None:
            if i >= libre_des:
                S, A, r24, sig = S_[i], A_[i], R_[i], G_[i]
                j = choix_entree(S, A, r24, p)
                if j is not None and np.isfinite(logp[i + 1, j]):
                    tenu, d_e, e, px_e = j, i, i + 1, float(logp[i + 1, j])
                    stop = px_e - p.k_stop * float(sig[j]) * 4.0      # −k σ √16 ; jamais abaissé
            i += 1
            continue
        motif = None
        if np.isfinite(logp[i, tenu]) and logp[i, tenu] <= stop:
            motif = "stop"
        elif i - d_e >= p.detention_max:
            motif = "duree"
        else:
            if not maintenir(S_[i], A_[i], tenu, p):
                motif = "potentiel_epuise"
        if motif is None and i == T - 2:
            motif = "fin"
        if motif is not None:
            k = i + 1
            while k < len(logp) and not np.isfinite(logp[k, tenu]):   # marché indisponible : vente dès le retour
                k += 1
            if k >= len(logp):
                break
            out.append(Transaction(tenu, d_e, e, i, k, float(logp[k, tenu]) - px_e, motif))
            tenu, libre_des = None, k + p.carence
        i += 1
    return out


def hasard_apparie(closes: pd.DataFrame, tx: list[Transaction], tirages: int = 1000,
                   graine: int = 20261205) -> np.ndarray:
    """Témoin de SÉLECTION : mêmes instants d'entrée et de sortie que MS, actif tiré au hasard parmi les actifs
    disponibles à l'entrée ET à la sortie. Retour : moyenne du rendement brut log par transaction, pour chaque tirage."""
    logp = np.log(closes.to_numpy(float))
    rng = np.random.default_rng(graine)
    res = np.zeros(tirages)
    if not tx:
        return res * np.nan
    cand = []
    for t in tx:
        ok = np.flatnonzero(np.isfinite(logp[t.entree]) & np.isfinite(logp[t.sortie]))
        cand.append((ok, logp[t.sortie, ok] - logp[t.entree, ok]))
    for k in range(tirages):
        res[k] = float(np.mean([r[rng.integers(len(r))] for _, r in cand]))
    return res


def moyenne_univers(closes: pd.DataFrame, tx: list[Transaction]) -> np.ndarray:
    """Espérance du hasard apparié, transaction par transaction (moyenne équipondérée de l'univers disponible)."""
    logp = np.log(closes.to_numpy(float))
    out = []
    for t in tx:
        r = logp[t.sortie] - logp[t.entree]
        out.append(float(np.nanmean(r)) if np.isfinite(r).any() else np.nan)
    return np.array(out)


# =============================================================== adaptateur pour le moteur d'essai
class MethodeMS:
    """La même logique branchée sur ``backend.essai.moteur`` : ``evaluer`` (entrée) et ``PolitiqueMS`` (maintien)."""

    def __init__(self, p: ParamsMS | None = None, nom: str = "MS") -> None:
        self.p = p or ParamsMS()
        self.nom = nom

    def _matrice(self, ctx: Any) -> tuple[pd.DataFrame, int]:
        mk = sorted(ctx.bougies)
        series = {m: ctx.bougies[m]["close"] for m in mk if len(ctx.bougies[m])}
        if not series:
            return pd.DataFrame(), -1
        b = ctx.cadence_min * 60_000
        fin = (ctx.t_ms // b) * b - b                  # dernière bougie clôturée
        idx = np.arange(fin - (self.p.calib + 1) * b, fin + 1, b, dtype="int64")
        c = pd.DataFrame({m: s[~s.index.duplicated(keep=False)].reindex(idx) for m, s in series.items()}, index=idx)
        return c, len(c) - 1

    def evaluer(self, ctx: Any) -> list[Any]:
        from .moteur import Signal
        c, i = self._matrice(ctx)
        if i < self.p.calib - 1:
            return []
        logp = np.log(c.to_numpy(float))
        S, A, r24, sig = scores(logp, i, self.p)
        j = choix_entree(S, A, r24, self.p)
        if j is None:
            return []
        m = str(c.columns[j])
        if m not in ctx.livres:
            return []
        bid = ctx.livres[m].bid
        stop = bid * Decimal(str(float(np.exp(-self.p.k_stop * float(sig[j]) * 4.0))))
        return [Signal(m, float(S[j]), 15 * max(self.p.horizons), stop, f"MS S={S[j]:.2f} A={int(A[j])}")]


class PolitiqueMS:
    def __init__(self, methode: MethodeMS) -> None:
        self.m = methode

    def evaluer(self, ctx: Any, position: Any) -> Any:
        from .moteur import Sortie
        p = self.m.p
        if ctx.t_ms - position.entree_ms >= p.detention_max * ctx.cadence_min * 60_000:
            return Sortie(True, raison="durée maximale")
        c, i = self.m._matrice(ctx)
        if position.marche not in c.columns or i < p.calib - 1:
            return Sortie(False)
        S, A, _, _ = scores(np.log(c.to_numpy(float)), i, p)
        j = list(c.columns).index(position.marche)
        if not maintenir(S, A, j, p):
            return Sortie(True, raison=f"potentiel épuisé (S={S[j]:.2f})")
        return Sortie(False)

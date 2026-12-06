"""PATCH 16 — méthodes EXPÉRIMENTALES du moteur d'essai (simulation isolée, jamais le portefeuille principal).

Aucune de ces méthodes n'est présentée comme rentable :
- ``M1`` / ``M2`` : références expérimentales R16 (``momentum_relatif.py``), négatives sur 420 jours même sans frais,
  reprises SANS modification de leurs paramètres pour mesurer leur comportement en direct ;
- ``MS_court`` : momentum relatif sélectif multi-horizons, variante choisie sur la calibration (avantage avant frais
  NON démontré en validation, p = 0,27) ;
- ``MS_pre`` : hypothèse PRÉ-ENREGISTRÉE (seuil 1,5 ; 4 h / 12 h / 24 h ; détention 24 h max) : la seule variante à
  p < 0,05 en validation, non retenue (sélection a posteriori) ; elle n'est observée que sur des données FUTURES ;
- ``MS_moyen`` : même logique sur 12 h / 24 h / 48 h, détention 7 jours max (moyen terme, complémentaire, non étudié) ;
- ``HASARD`` : témoin (actif tiré au hasard, déterministe, même protection) ; ``CASH`` : témoin euros.
Les variantes écartées (R11/R16 mécanique à 15 min sous d'autres paramètres, 15 stratégies historiques, rebond,
volume soutenu…) ne sont PAS réintroduites.

La protection (stop natif, plafond de perte, suivi) est celle du MOTEUR, identique pour toutes les méthodes."""
from __future__ import annotations

import hashlib
from decimal import Decimal
from typing import Any

import numpy as np
import pandas as pd

from . import momentum_relatif as r16
from .momentum_selectif import MethodeMS, ParamsMS, PolitiqueMS
from .moteur import ContexteCausal, PositionVue, Signal, Sortie, SortieStopEtDuree

Q_MS = 900_000
FENETRE_DECISION_MS = 5 * 60_000   # une décision n'est prise que dans les 5 min qui suivent la clôture de la barre


def _derniere_barre(ctx: ContexteCausal) -> int | None:
    fin = (ctx.t_ms // Q_MS) * Q_MS - Q_MS
    return fin if ctx.t_ms - (fin + Q_MS) <= FENETRE_DECISION_MS else None


class MethodeR16:
    """R16 (M1 ou M2) en direct : décision à la clôture des barres alignées (une toutes les ``espacement`` barres),
    calibration 60 barres, signal 4 barres, garde S > 0 et rendement absolu > 0, égalité en tête -> abstention.
    Différence documentée avec l'étude : exécution dans la minute suivant la clôture (l'étude retardait d'une barre)."""

    def __init__(self, methode: str, p: r16.Protocole | None = None) -> None:
        if methode not in ("M1", "M2"):
            raise ValueError(methode)
        self.nom, self.m, self.p = methode, methode, p or r16.Protocole()

    def evaluer(self, ctx: ContexteCausal) -> list[Signal]:
        fin = _derniere_barre(ctx)
        if fin is None or (fin // Q_MS) % self.p.espacement != 0 or r16.FACTEUR not in ctx.bougies:
            return []
        n = self.p.calib + self.p.signal + 2
        idx = np.arange(fin - (n - 1) * Q_MS, fin + 1, Q_MS, dtype="int64")
        c = pd.DataFrame({m: df["close"][~df.index.duplicated(keep=False)].reindex(idx)
                          for m, df in ctx.bougies.items() if len(df)}, index=idx)
        if r16.FACTEUR not in c.columns:
            return []
        sc = r16.scores_a(r16.log_rendements(c), len(c) - 1, self.p)
        sc = sc.drop(index=[r16.FACTEUR], errors="ignore")
        choix = r16.choisir(sc, self.m)
        if choix is None or choix not in ctx.livres:
            return []
        score = float(sc.loc[choix, "S" if self.m == "M1" else "Z"])
        return [Signal(choix, score, 15 * self.p.detention, Decimal(0), f"R16 {self.m}")]


class PolitiqueR16(SortieStopEtDuree):
    """Sortie fixe après ``detention`` barres (politique A de l'étude)."""

    def __init__(self, p: r16.Protocole | None = None) -> None:
        super().__init__(15 * (p or r16.Protocole()).detention)


class Hasard:
    """Témoin : à chaque nouvelle barre 15 min, probabilité ``q`` d'acheter un actif tiré au hasard (empreinte
    déterministe de l'instant : rejouable, indépendante de l'ordre des marchés)."""

    def __init__(self, q: float = 0.1, graine: int = 20261205, exclure: tuple[str, ...] = (r16.FACTEUR,)) -> None:
        self.nom, self.q, self.graine, self.exclure = "HASARD", q, graine, exclure

    def evaluer(self, ctx: ContexteCausal) -> list[Signal]:
        fin = _derniere_barre(ctx)
        if fin is None:
            return []
        h = int.from_bytes(hashlib.blake2b(f"{self.graine}|{fin}".encode(), digest_size=8).digest(), "big")
        if (h % 10_000) / 10_000 >= self.q:
            return []
        cand = sorted(m for m in ctx.livres if m not in self.exclure and m in ctx.bougies)
        if not cand:
            return []
        m = cand[(h // 10_000) % len(cand)]
        return [Signal(m, 0.0, 360, Decimal(0), "témoin hasard")]


class Cash:
    nom = "CASH"

    def evaluer(self, ctx: ContexteCausal) -> list[Signal]:
        return []


class SortieCash:
    def evaluer(self, ctx: ContexteCausal, position: PositionVue) -> Sortie:
        return Sortie(False)


class MethodeMSCarence(MethodeMS):
    """``MethodeMS`` + exclusion du facteur BTC (comme l'étude) + carence après une sortie (comme l'étude)."""

    def __init__(self, p: ParamsMS, nom: str, exclure: tuple[str, ...] = (r16.FACTEUR,)) -> None:
        super().__init__(p, nom)
        self.exclure = exclure

    def _matrice(self, ctx: Any) -> tuple[pd.DataFrame, int]:
        c, i = super()._matrice(ctx)
        return c.drop(columns=[m for m in self.exclure if m in c.columns]), i

    def evaluer(self, ctx: Any) -> list[Any]:
        if _derniere_barre(ctx) is None:
            return []
        derniere = max(ctx.dernieres_sorties.values(), default=0)
        if ctx.t_ms - derniere < self.p.carence * Q_MS:
            return []
        return super().evaluer(ctx)


MS_COURT = ParamsMS(horizons=(4, 16, 48, 96), seuil_entree=0.5, accord_entree=3, accord_maintien=2,
                    detention_max=192)
MS_PRE = ParamsMS(horizons=(16, 48, 96), seuil_entree=1.5, accord_entree=2, accord_maintien=2, detention_max=96)
MS_MOYEN = ParamsMS(horizons=(48, 96, 192), seuil_entree=1.0, accord_entree=2, accord_maintien=2,
                    detention_max=7 * 96, carence=16)


def catalogue() -> list[tuple[Any, Any]]:
    """Les bras expérimentaux (méthode, politique de sortie). Court terme en priorité, moyen terme complémentaire."""
    out: list[tuple[Any, Any]] = []
    for m in ("M1", "M2"):
        out.append((MethodeR16(m), PolitiqueR16()))
    for nom, p in (("MS_court", MS_COURT), ("MS_pre", MS_PRE), ("MS_moyen", MS_MOYEN)):
        meth = MethodeMSCarence(p, nom)
        out.append((meth, PolitiqueMS(meth)))
    out.append((Hasard(), SortieStopEtDuree(360)))
    out.append((Cash(), SortieCash()))
    return out

"""PATCH 23 (complément) — RÉACTIVITÉ EN TEMPS RÉEL : détection incrémentale des mouvements significatifs.

Chaque transaction publique reçue par le WebSocket Bitvavo met à jour, en O(1), l'état de son marché : dernier prix,
prix de chaque seconde (2 min), variance exponentielle des rendements à la seconde, volume par seconde (5 min), écart
achat/vente du carnet. Un mouvement est SIGNIFICATIF quand il dépasse À LA FOIS un multiple de la volatilité récente du
marché et un plancher absolu supérieur aux frais aller-retour (aucun signal sur le bruit, aucun seuil abaissé pour la
vitesse). Le détecteur ne décide RIEN : il désigne le marché à réévaluer tout de suite par le moteur, avec les mêmes
stratégies, la même garde statistique et les mêmes protections que le cycle normal.

Règles PRÉ-ENREGISTRÉES (non optimisées sur les résultats) :
- rapide  : |variation 10 s| ≥ max(4 σ√10, 0,30 %) ;
- soutenu : |variation 60 s| ≥ max(4 σ√60, 0,60 %) ;
- afflux  : volume des 10 dernières secondes ≥ 3 × le rythme des 5 dernières minutes ET |variation 10 s| ≥ 0,15 %.
σ = écart-type exponentiel (demi-vie ≈ 5 min) des rendements à la seconde, mis à jour seulement quand le prix bouge.
Anti-rebond : au plus un déclenchement par marché et par seconde.
"""
from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass, field
from typing import Any

Z = 4.0
PLANCHER_10S = 0.003
PLANCHER_60S = 0.006
AFFLUX_MIN = 3.0
AFFLUX_VARIATION = 0.0015
ALPHA = 1 - 0.5 ** (1 / 300)     # demi-vie de 300 secondes
VAR_INITIALE = 0.0005 ** 2       # 0,05 % par seconde tant que le marché n'a pas d'historique
ANTI_REBOND_MS = 1_000


@dataclass
class EtatReactif:
    px: float | None = None
    sec: int = -1
    secondes: deque[tuple[int, float]] = field(default_factory=lambda: deque(maxlen=121))   # (seconde, dernier prix)
    volumes: deque[list[float]] = field(default_factory=lambda: deque(maxlen=301))         # [seconde, volume EUR]
    var: float = VAR_INITIALE
    n_rendements: int = 0
    bid: float | None = None
    ask: float | None = None
    dernier_declenchement_ms: int = 0
    evenements: int = 0

    def prix_il_y_a(self, sec: int, s: int) -> float | None:
        """Dernier prix connu à la seconde `sec − s` (ou avant). None si l'historique est trop court."""
        cible = sec - s
        for t, p in reversed(self.secondes):
            if t <= cible:
                return p
        return None

    def volume(self, sec: int, s: int) -> float:
        return sum(v for t, v in self.volumes if sec - s < t <= sec)


class Reacteur:
    """État incrémental de tous les marchés suivis par le WebSocket ; `transaction` renvoie un événement ou None."""

    def __init__(self) -> None:
        self.marches: dict[str, EtatReactif] = {}
        self.transactions = 0
        self.declenchements = 0

    def etat(self, mk: str) -> EtatReactif:
        e = self.marches.get(mk)
        if e is None:
            e = self.marches[mk] = EtatReactif()
        return e

    def carnet(self, mk: str, bid: float | None, ask: float | None) -> None:
        e = self.etat(mk)
        e.bid, e.ask = bid, ask

    def transaction(self, mk: str, ts_ms: int, px: float, q: float, recu_ms: int) -> dict[str, Any] | None:
        if px <= 0 or q <= 0:
            return None
        self.transactions += 1
        e = self.etat(mk)
        e.evenements += 1
        sec = ts_ms // 1000
        if e.px is not None and px != e.px and sec >= e.sec:
            r = math.log(px / e.px)
            e.var = (1 - ALPHA) * e.var + ALPHA * r * r
            e.n_rendements += 1
        e.px = px
        if not e.secondes or e.secondes[-1][0] < sec:
            e.secondes.append((sec, px))
        elif e.secondes[-1][0] == sec:
            e.secondes[-1] = (sec, px)
        e.sec = max(e.sec, sec)
        if not e.volumes or e.volumes[-1][0] < sec:
            e.volumes.append([sec, 0.0])
        if e.volumes[-1][0] == sec:
            e.volumes[-1][1] += px * q
        return self._detecter(mk, e, sec, recu_ms, ts_ms)

    def _detecter(self, mk: str, e: EtatReactif, sec: int, recu_ms: int, ts_ms: int) -> dict[str, Any] | None:
        if recu_ms - e.dernier_declenchement_ms < ANTI_REBOND_MS or e.px is None:
            return None
        sigma = math.sqrt(e.var)
        p10, p60 = e.prix_il_y_a(sec, 10), e.prix_il_y_a(sec, 60)
        r10 = math.log(e.px / p10) if p10 else None
        r60 = math.log(e.px / p60) if p60 else None
        motif = None
        if r10 is not None and abs(r10) >= max(Z * sigma * math.sqrt(10), PLANCHER_10S):
            motif = "mouvement rapide (10 s)"
        elif r60 is not None and abs(r60) >= max(Z * sigma * math.sqrt(60), PLANCHER_60S):
            motif = "mouvement soutenu (60 s)"
        else:
            v10, v300 = e.volume(sec, 10), e.volume(sec, 300)
            rythme = (v300 - v10) / 290 if v300 > v10 else 0.0
            if rythme > 0 and v10 / 10 >= AFFLUX_MIN * rythme and r10 is not None and abs(r10) >= AFFLUX_VARIATION:
                motif = "accélération du volume"
        if motif is None:
            return None
        e.dernier_declenchement_ms = recu_ms
        self.declenchements += 1
        r = r10 if motif != "mouvement soutenu (60 s)" else r60
        spread = ((e.ask - e.bid) / ((e.ask + e.bid) / 2) * 1e4) if e.bid and e.ask and e.ask > e.bid else None
        return {"market": mk, "motif": motif, "sens": "hausse" if (r or 0) > 0 else "baisse",
                "variation_10s": r10, "variation_60s": r60, "sigma_1s": sigma, "prix": e.px,
                "spread_bps": spread, "volume_10s_eur": e.volume(sec, 10), "ts_echange_ms": ts_ms, "recu_ms": recu_ms}


def quantile(x: list[float], q: float) -> float | None:
    if not x:
        return None
    s = sorted(x)
    return s[min(len(s) - 1, max(0, math.ceil(q * len(s)) - 1))]

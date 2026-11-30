"""PATCH 14 — analyse haute fréquence (chaque seconde) et chandeliers multi-temporels construits sur données réelles.

Entrées (déjà reçues par le moteur, AUCUNE donnée inventée) :
- carnet d'ordres du WebSocket Bitvavo (canal `book`, horodaté par l'échange) : meilleurs prix, profondeur ;
- transactions publiques du WebSocket (canal `trades`) : prix, quantité, côté de l'agresseur (acheteur / vendeur) ;
- bougies 1 min de l'API REST au démarrage (historique), puis mises à jour par les transactions.

Sorties : une photographie par marché et par seconde (variations, accélération, volatilité, pression acheteuse,
déséquilibre du carnet, liquidité, spread, supports / résistances, tendances 1, 5, 10, 30 min et 1 h). Les bougies de
5, 10, 30 min et 1 h sont AGRÉGÉES à partir des bougies 1 min réelles : une période n'est « clôturée » que lorsque son
heure de fin est passée ; une minute sans transaction n'est jamais comblée (le nombre de minutes présentes est publié).
Coût : O(1) par transaction, O(nombre de marchés) par seconde ; aucune dépendance lourde.
"""
from __future__ import annotations

import math
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any

# Correction du PATCH 14 : temporalités DÉCISIONNELLES 3, 5, 10, 30 min et 1 h (le 1 min n'est plus une temporalité de
# décision ; les bougies 1 min réelles restent la matière première de toutes les autres)
UNITES_MIN = (3, 5, 10, 30, 60)
MIN_MS = 60_000


@dataclass
class Bougie:
    t: int            # début de la minute (ms, UTC)
    o: float
    h: float
    b: float
    c: float
    v: float = 0.0    # volume (base)
    va: float = 0.0   # volume des transactions à l'ACHAT (agresseur acheteur)
    vv: float = 0.0   # volume des transactions à la VENTE

    def maj(self, px: float, q: float, cote: str | None) -> None:
        self.h, self.b, self.c = max(self.h, px), min(self.b, px), px
        self.v += q
        if cote == "buy":
            self.va += q
        elif cote == "sell":
            self.vv += q


def agreger(minutes: list[Bougie], n: int, maintenant_ms: int) -> list[dict[str, Any]]:
    """Bougies de `n` minutes alignées sur l'heure UTC, construites UNIQUEMENT à partir des minutes présentes.
    `close` = clôturée (fin de période passée) ; `minutes` = nombre de minutes réelles agrégées (trous visibles)."""
    out: dict[int, dict[str, Any]] = {}
    pas = n * MIN_MS
    for m in sorted(minutes, key=lambda x: x.t):
        k = m.t // pas * pas
        g = out.get(k)
        if g is None:
            out[k] = {"t": k, "o": m.o, "h": m.h, "b": m.b, "c": m.c, "v": m.v, "va": m.va, "vv": m.vv, "minutes": 1,
                      "close": k + pas <= maintenant_ms}
        else:
            g.update(h=max(g["h"], m.h), b=min(g["b"], m.b), c=m.c, v=g["v"] + m.v, va=g["va"] + m.va,
                     vv=g["vv"] + m.vv, minutes=g["minutes"] + 1)
    return [out[k] for k in sorted(out)]


@dataclass
class EtatMarche:
    marche: str
    minutes: deque[Bougie] = field(default_factory=lambda: deque(maxlen=24 * 60))   # 24 h de bougies 1 min
    secondes: deque[tuple[int, float]] = field(default_factory=lambda: deque(maxlen=900))  # (ms, prix médian) 15 min
    trades: deque[tuple[int, float, float, str]] = field(default_factory=lambda: deque(maxlen=5000))
    bid: float | None = None
    ask: float | None = None
    prof_bid: float = 0.0     # profondeur (EUR) à moins de 1 % du meilleur prix
    prof_ask: float = 0.0
    top_bid: float = 0.0      # quantités des 5 meilleurs niveaux (déséquilibre)
    top_ask: float = 0.0
    maj_ms: int = 0
    delai_echange_ms: int | None = None
    # compteurs par seconde (achat, vente, nombre) : sommes sur 30 s / 5 min en O(300), jamais sur toutes les transactions
    par_seconde: deque[list[float]] = field(default_factory=lambda: deque(maxlen=300))
    _tf_cle: tuple[int, int] = (0, 0)
    _tf: dict[int, list[dict[str, Any]]] = field(default_factory=dict)

    def transaction(self, ts: int, px: float, q: float, cote: str | None) -> None:
        if px <= 0 or q <= 0:
            return
        self.trades.append((ts, px, q, cote or ""))
        sec = ts // 1000
        if not self.par_seconde or self.par_seconde[-1][0] < sec:
            self.par_seconde.append([sec, 0.0, 0.0, 0.0])
        cible = self.par_seconde[-1] if self.par_seconde[-1][0] == sec else next(
            (x for x in reversed(self.par_seconde) if x[0] == sec), None)
        if cible is not None:
            cible[1] += q if cote == "buy" else 0.0
            cible[2] += q if cote == "sell" else 0.0
            cible[3] += 1
        t = ts // MIN_MS * MIN_MS
        if self.minutes and self.minutes[-1].t == t:
            self.minutes[-1].maj(px, q, cote)
        elif not self.minutes or t > self.minutes[-1].t:
            b = Bougie(t, px, px, px, px)
            b.maj(px, q, cote)
            self.minutes.append(b)
        # transaction plus ancienne que la dernière minute (réordonnancement) : ignorée, jamais réécrite

    def charger_historique(self, rows: list[list[Any]]) -> None:
        """Bougies 1 min REST [t, o, h, l, c, v] (ordre quelconque), sans écraser les minutes déjà construites."""
        connues = {m.t for m in self.minutes}
        nouvelles = [Bougie(int(r[0]), float(r[1]), float(r[2]), float(r[3]), float(r[4]), float(r[5]))
                     for r in rows if int(r[0]) not in connues]
        tout = sorted([*self.minutes, *nouvelles], key=lambda m: m.t)[-(self.minutes.maxlen or 1440):]
        self.minutes.clear()
        self.minutes.extend(tout)

    def carnet(self, bids: list[tuple[float, float]], asks: list[tuple[float, float]], recu_ms: int,
               echange_ms: int | None = None) -> None:
        if not bids or not asks:
            return
        self.bid, self.ask = bids[0][0], asks[0][0]
        self.prof_bid = sum(p * q for p, q in bids if p >= self.bid * 0.99)
        self.prof_ask = sum(p * q for p, q in asks if p <= self.ask * 1.01)
        self.top_bid = sum(q for _, q in bids[:5])
        self.top_ask = sum(q for _, q in asks[:5])
        self.maj_ms = recu_ms
        self.delai_echange_ms = (recu_ms - echange_ms) if echange_ms else None


def _ret(serie: deque[tuple[int, float]], maintenant: int, s: int) -> float | None:
    """Variation du prix médian sur les `s` dernières secondes (None si pas de point assez ancien)."""
    cible = maintenant - s * 1000
    ancien = None
    for t, p in serie:
        if t <= cible:
            ancien = p
        else:
            break
    return (serie[-1][1] / ancien - 1) if ancien and serie else None


def _tendance(b: list[dict[str, Any]]) -> str:
    cl = [x["c"] for x in b if x["close"]][-6:]
    if len(cl) < 3:
        return "indéterminée"
    pente = (cl[-1] - cl[0]) / cl[0]
    return "haussière" if pente > 0.002 else "baissière" if pente < -0.002 else "plate"


def _minutes_recentes(e: EtatMarche, depuis_ms: int) -> int:
    n = 0
    for m in reversed(e.minutes):
        if m.t < depuis_ms:
            break
        n += 1
    return n


def temporalites(e: EtatMarche, maintenant_ms: int) -> dict[int, list[dict[str, Any]]]:
    """Bougies 1/5/10/30/60 min : les périodes CLÔTURÉES ne sont recalculées qu'à l'arrivée d'une nouvelle minute ;
    seule la période en cours (au plus 60 minutes) est recalculée à chaque seconde."""
    if not e.minutes:
        return {n: [] for n in UNITES_MIN}
    cle = (len(e.minutes), e.minutes[-1].t)
    minutes = list(e.minutes)
    if cle != e._tf_cle:
        e._tf_cle = cle
        e._tf = {n: agreger(minutes[-(n * 30):], n, maintenant_ms) for n in UNITES_MIN}
    out = {}
    for n in UNITES_MIN:
        pas = n * MIN_MS
        debut = maintenant_ms // pas * pas
        clos = [x for x in e._tf[n] if x["t"] < debut]
        for x in clos:
            x["close"] = True
        cour = agreger([m for m in minutes[-n:] if m.t >= debut], n, maintenant_ms)
        out[n] = (clos + cour)[-30:]
    return out


def analyser(e: EtatMarche, maintenant_ms: int) -> dict[str, Any] | None:
    """Photographie de la seconde. None si les données nécessaires manquent ou sont périmées (> 10 s)."""
    if e.bid is None or e.ask is None or maintenant_ms - e.maj_ms > 10_000:
        return None
    mid = (e.bid + e.ask) / 2
    if not e.secondes or maintenant_ms - e.secondes[-1][0] >= 1000:
        e.secondes.append((maintenant_ms, mid))
    r1, r10, r60 = (_ret(e.secondes, maintenant_ms, s) for s in (1, 10, 60))
    r300 = _ret(e.secondes, maintenant_ms, 300)
    rets = [e.secondes[i][1] / e.secondes[i - 1][1] - 1 for i in range(max(1, len(e.secondes) - 300), len(e.secondes))]
    vol = math.sqrt(sum(x * x for x in rets) / len(rets)) if len(rets) >= 10 else None
    s30, s300 = maintenant_ms // 1000 - 30, maintenant_ms // 1000 - 300
    va = sum(x[1] for x in e.par_seconde if x[0] >= s30)
    vv = sum(x[2] for x in e.par_seconde if x[0] >= s30)
    pression = va / (va + vv) if va + vv > 0 else None
    n_recent = sum(x[3] for x in e.par_seconde if x[0] >= s30)
    n_5min = sum(x[3] for x in e.par_seconde if x[0] >= s300)
    afflux = (n_recent / 30) / (n_5min / 300) if n_5min >= 10 else None   # cadence des transactions : 30 s vs 5 min
    desequilibre = (e.top_bid - e.top_ask) / (e.top_bid + e.top_ask) if e.top_bid + e.top_ask > 0 else None
    tf = temporalites(e, maintenant_ms)
    h60 = [x for x in tf[60] if x["close"]][-24:] or tf[60]
    support = min((x["b"] for x in tf[5][-12:]), default=None)
    resistance = max((x["h"] for x in tf[5][-12:]), default=None)
    accel = (r10 - (r60 or 0) / 6) if r10 is not None else None   # élan récent vs élan moyen de la minute
    return {
        "ts": maintenant_ms, "prix": mid, "bid": e.bid, "ask": e.ask,
        "spread_bps": (e.ask - e.bid) / mid * 1e4, "var_1s": r1, "var_10s": r10, "var_60s": r60, "var_5min": r300,
        "acceleration": accel, "volatilite_1s": vol, "pression_acheteuse_30s": pression, "afflux_transactions": afflux,
        "desequilibre_carnet": desequilibre, "liquidite_eur_1pct": min(e.prof_bid, e.prof_ask),
        "support_1h": support, "resistance_1h": resistance,
        "tendances": {f"{n}m" if n < 60 else "1h": _tendance(tf[n]) for n in UNITES_MIN},
        "bougies_en_cours": {f"{n}m" if n < 60 else "1h": (tf[n][-1] if tf[n] and not tf[n][-1]["close"] else None)
                             for n in UNITES_MIN},
        "minutes_presentes_1h": _minutes_recentes(e, maintenant_ms - 3_600_000),
        "tendance_1h_long": _tendance(h60),
        "delai_echange_ms": e.delai_echange_ms,
    }


class AnalyseurHF:
    """Ensemble des marchés suivis + mesure des délais (réception → analyse → décision)."""

    def __init__(self) -> None:
        self.marches: dict[str, EtatMarche] = {}
        self.dernieres: dict[str, dict[str, Any]] = {}
        self.durees_ms: deque[float] = deque(maxlen=600)
        self.cycles = 0

    def etat(self, m: str) -> EtatMarche:
        if m not in self.marches:
            self.marches[m] = EtatMarche(m)
        return self.marches[m]

    def seconde(self, maintenant_ms: int) -> dict[str, dict[str, Any]]:
        t0 = time.perf_counter()
        out = {}
        for m, e in self.marches.items():
            a = analyser(e, maintenant_ms)
            if a is not None:
                out[m] = a
        self.dernieres = out
        self.durees_ms.append((time.perf_counter() - t0) * 1000)
        self.cycles += 1
        return out

    def mesures(self) -> dict[str, Any]:
        d = sorted(self.durees_ms)
        return {"cycles": self.cycles, "marches": len(self.marches), "analyses": len(self.dernieres),
                "duree_ms_mediane": round(d[len(d) // 2], 3) if d else None,
                "duree_ms_p99": round(d[min(len(d) - 1, int(len(d) * 0.99))], 3) if d else None}

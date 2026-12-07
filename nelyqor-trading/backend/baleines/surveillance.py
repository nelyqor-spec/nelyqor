"""PATCH 21 — surveillance des baleines et des gros ordres, sur données PUBLIQUES et RÉELLES de Bitvavo.

Ce que le module observe (rien n'est inventé, aucune identité n'est connue) :
1. GROS ORDRES EXÉCUTÉS : les transactions publiques du WebSocket (canal `trades` : prix, quantité, côté du preneur)
   sont regroupées en ORDRES : un ordre au marché qui consomme plusieurs niveaux du carnet produit plusieurs transactions
   au même horodatage et du même côté. Un ordre est « baleine » si son montant en euros dépasse un seuil CAUSAL propre au
   marché : max(plancher, 99,5e centile des ordres récents du même marché, calculé AVANT l'ordre). Tant que le marché n'a
   pas 300 ordres observés, seul un plancher élevé s'applique (seuil « en apprentissage », publié comme tel).
2. MURS DU CARNET : niveaux du carnet WebSocket (50 meilleurs de chaque côté) à moins de 2 % du milieu dont le montant
   dépasse max(plancher, 8 × médiane des niveaux voisins). Leur apparition, leur durée et leur retrait sont journalisés ;
   un mur retiré avant d'être atteint est un FAIT observé, pas la preuve d'une manipulation.
3. PRESSION DES BALEINES par marché (15 min, 1 h, 24 h) : montants acheteurs et vendeurs des ordres baleines, solde, part
   du volume total. État sur 1 h : « accumulation » (solde ≥ +60 % du volume baleine, au moins 3 ordres), « distribution »
   (≤ −60 %), « neutre », ou « insuffisant ». Ces seuils sont des HYPOTHÈSES pré-enregistrées (étude
   `scripts/etude_baleines.py`), pas des réglages validés.

Intégration aux décisions (EXPÉRIMENTALE, désactivée par défaut, voir `MODES`) :
- « observation » (défaut) : chaque achat proposé par le moteur reçoit le contexte des baleines dans sa trace ; si le
  filtre l'aurait refusé, le fait est journalisé pour comparaison ultérieure ; AUCUN effet sur la décision ;
- « filtre_simulation » : en SIMULATION seulement, un achat est REFUSÉ quand le marché est en « distribution ». Le
  filtre ne peut que refuser : il ne déclenche, n'avance ni n'agrandit jamais un achat. Le mode réel n'est jamais filtré
  ni modifié par ce module ; une donnée absente ou insuffisante ne refuse jamais.

Coût : O(1) par transaction, O(50) par mise à jour de carnet, seuils recalculés au plus 20 marchés par seconde.
"""
from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass, field
from typing import Any

import numpy as np

MODES = ("observation", "filtre_simulation", "arret")
MODE_DEFAUT = "observation"

QUANTILE = 0.995
MIN_ORDRES_CALIBRES = 300
PLANCHER_EUR = 10_000.0            # aucun ordre sous ce montant n'est qualifié de « baleine », quel que soit le marché
PLANCHER_NON_CALIBRE_EUR = 50_000.0
TAILLE_HISTO = 4000                # ordres récents par marché servant au centile (anneau float32 : 16 ko par marché)
RECALCUL_MS = 60_000
TOLERANCE_ORDRE_MS = 2             # transactions d'un même ordre : même côté, horodatages à ≤ 2 ms
MUR_DISTANCE = 0.02
MUR_MULTIPLE = 8.0
MUR_PLANCHER_EUR = 25_000.0
ETAT_PART = 0.6
ETAT_MIN_ORDRES = 3
FENETRES_MS = {"15min": 15 * 60_000, "1h": 3_600_000, "24h": 86_400_000}
MAX_EVENEMENTS = 500
MAX_DECISIONS = 300


def seuil_baleine(montants_passes: np.ndarray) -> tuple[float, bool]:
    """Seuil causal d'un marché à partir des montants (EUR) des ordres PASSÉS : (seuil, calibré ?)."""
    x = montants_passes[np.isfinite(montants_passes)]
    if len(x) < MIN_ORDRES_CALIBRES:
        return PLANCHER_NON_CALIBRE_EUR, False
    return max(PLANCHER_EUR, float(np.quantile(x, QUANTILE))), True


def etat_pression(achat_eur: float, vente_eur: float, n: int) -> str:
    """État de la pression des baleines sur une fenêtre (hypothèse pré-enregistrée, non validée)."""
    tot = achat_eur + vente_eur
    if n < ETAT_MIN_ORDRES or tot <= 0:
        return "insuffisant"
    part = (achat_eur - vente_eur) / tot
    return "accumulation" if part >= ETAT_PART else "distribution" if part <= -ETAT_PART else "neutre"


def regrouper_ordres(ts: np.ndarray, px: np.ndarray, q: np.ndarray, buy: np.ndarray) -> dict[str, np.ndarray]:
    """Version vectorisée (étude historique) du regroupement des transactions en ordres : transactions triées, même côté,
    écart ≤ TOLERANCE_ORDRE_MS avec la précédente. Renvoie ts (premier), eur (somme), buy, prix moyen, n transactions."""
    o = np.argsort(ts, kind="stable")
    ts, px, q, buy = ts[o], px[o], q[o], buy[o]
    nouveau = np.ones(len(ts), dtype=bool)
    if len(ts) > 1:
        nouveau[1:] = (np.diff(ts) > TOLERANCE_ORDRE_MS) | (buy[1:] != buy[:-1])
    gid = np.cumsum(nouveau) - 1
    eur = px * q
    n = int(gid[-1]) + 1 if len(gid) else 0
    s_eur = np.bincount(gid, weights=eur, minlength=n)
    s_q = np.bincount(gid, weights=q, minlength=n)
    debut = np.flatnonzero(nouveau)
    return {"ts": ts[debut], "eur": s_eur, "buy": buy[debut], "prix": np.divide(s_eur, s_q, out=np.zeros(n), where=s_q > 0),
            "n": np.bincount(gid, minlength=n)}


def seuils_causaux(ts: np.ndarray, eur: np.ndarray, recalcul_ms: int = RECALCUL_MS) -> np.ndarray:
    """Seuil de chaque ordre calculé UNIQUEMENT sur les ordres antérieurs (anneau de TAILLE_HISTO ordres, recalcul toutes
    les `recalcul_ms` comme en direct). Étude historique : même règle que le module en service."""
    out = np.empty(len(eur))
    seuil, dernier = PLANCHER_NON_CALIBRE_EUR, -(10 ** 18)
    for i in range(len(eur)):
        if ts[i] - dernier >= recalcul_ms:
            seuil = seuil_baleine(eur[max(0, i - TAILLE_HISTO):i])[0]
            dernier = int(ts[i])
        out[i] = seuil
    return out


@dataclass
class _Ordre:
    ts: int
    buy: bool
    eur: float = 0.0
    q: float = 0.0
    n: int = 0
    dernier_ts: int = 0


@dataclass
class EtatBaleines:
    marche: str
    histo: np.ndarray = field(default_factory=lambda: np.full(TAILLE_HISTO, np.nan, dtype=np.float32))
    pos: int = 0
    n_ordres: int = 0
    seuil: float = PLANCHER_NON_CALIBRE_EUR
    calibre: bool = False
    seuil_ms: int = 0
    en_cours: _Ordre | None = None
    baleines: deque[tuple[int, bool, float, float]] = field(default_factory=lambda: deque(maxlen=2000))  # ts, achat, €, px
    minutes: deque[list[float]] = field(default_factory=lambda: deque(maxlen=24 * 60))   # [minute, achat €, vente €]
    murs: dict[tuple[str, float], dict[str, Any]] = field(default_factory=dict)
    milieu: float | None = None
    plus_gros_eur: float = 0.0


class SurveillanceBaleines:
    def __init__(self, mode: str = MODE_DEFAUT) -> None:
        self.mode = mode if mode in MODES else MODE_DEFAUT
        self.marches: dict[str, EtatBaleines] = {}
        self.evenements: deque[dict[str, Any]] = deque(maxlen=MAX_EVENEMENTS)
        self.decisions: deque[dict[str, Any]] = deque(maxlen=MAX_DECISIONS)
        self.recus = 0
        self.ordres = 0
        self._tour = 0

    # ------------------------------------------------------------------ entrées
    def etat(self, mk: str) -> EtatBaleines:
        e = self.marches.get(mk)
        if e is None:
            e = self.marches[mk] = EtatBaleines(mk)
        return e

    def transaction(self, mk: str, ts: int, px: float, q: float, cote: str) -> None:
        """Transaction publique (WebSocket). O(1). Ne lève jamais sur une donnée invalide (ignorée)."""
        if self.mode == "arret" or not (px > 0 and q > 0 and math.isfinite(px * q)) or cote not in ("buy", "sell"):
            return
        self.recus += 1
        e = self.etat(mk)
        buy = cote == "buy"
        eur = px * q
        minute = ts // 60_000 * 60_000
        if not e.minutes or e.minutes[-1][0] != minute:
            e.minutes.append([float(minute), 0.0, 0.0])
        e.minutes[-1][1 if buy else 2] += eur
        o = e.en_cours
        if o is not None and o.buy == buy and 0 <= ts - o.dernier_ts <= TOLERANCE_ORDRE_MS:
            o.eur += eur
            o.q += q
            o.n += 1
            o.dernier_ts = ts
            return
        if o is not None:
            self._clore(e, o)
        e.en_cours = _Ordre(ts, buy, eur, q, 1, ts)

    def carnet(self, mk: str, bids: list[tuple[float, float]], asks: list[tuple[float, float]], ts: int) -> None:
        """Niveaux du carnet WebSocket (prix, quantité), meilleurs d'abord. Détecte les murs proches du milieu."""
        if self.mode == "arret" or not bids or not asks:
            return
        e = self.etat(mk)
        mid = (bids[0][0] + asks[0][0]) / 2
        if mid <= 0:
            return
        e.milieu = mid
        vus: set[tuple[str, float]] = set()
        for cote, niveaux in (("achat", bids), ("vente", asks)):
            proches = [(p, p * q) for p, q in niveaux if abs(p / mid - 1) <= MUR_DISTANCE and q > 0]
            if len(proches) < 5:
                continue
            med = float(np.median([x for _, x in proches]))
            lim = max(MUR_PLANCHER_EUR, MUR_MULTIPLE * med)
            for p, eur in proches:
                if eur < lim:
                    continue
                k = (cote, p)
                vus.add(k)
                m = e.murs.get(k)
                if m is None:
                    e.murs[k] = {"cote": cote, "prix": p, "eur": round(eur, 2), "depuis_ms": ts, "vu_ms": ts,
                                 "max_eur": round(eur, 2)}
                    if eur >= 2 * lim:
                        self._evenement(mk, ts, "mur_apparu", cote, eur, p)
                else:
                    m.update(eur=round(eur, 2), vu_ms=ts, max_eur=round(max(m["max_eur"], eur), 2))
        for k in [k for k in e.murs if k not in vus]:
            m = e.murs.pop(k)
            atteint = (m["cote"] == "achat" and bids[0][0] <= m["prix"]) or (m["cote"] == "vente" and asks[0][0] >= m["prix"])
            if ts - m["depuis_ms"] >= 10_000 and m["max_eur"] >= 2 * MUR_PLANCHER_EUR:
                self._evenement(mk, ts, "mur_consomme" if atteint else "mur_retire", m["cote"], m["max_eur"], m["prix"],
                                duree_s=round((ts - m["depuis_ms"]) / 1000))

    def seconde(self, now: int) -> None:
        """Clôture des ordres en suspens (plus de transaction depuis 1 s) et recalcul des seuils (≤ 20 marchés)."""
        for e in self.marches.values():
            if e.en_cours is not None and now - e.en_cours.dernier_ts > 1000:
                self._clore(e, e.en_cours)
                e.en_cours = None
        cles = list(self.marches)
        if not cles:
            return
        for i in range(min(20, len(cles))):
            e = self.marches[cles[(self._tour + i) % len(cles)]]
            if now - e.seuil_ms >= RECALCUL_MS:
                e.seuil, e.calibre = seuil_baleine(e.histo[~np.isnan(e.histo)].astype(float))
                e.seuil_ms = now
        self._tour = (self._tour + 20) % max(1, len(cles))

    # ------------------------------------------------------------------ lecture
    def pression(self, mk: str, now: int, fenetre: str = "1h") -> dict[str, Any]:
        e = self.marches.get(mk)
        if e is None:
            return {"etat": "insuffisant", "ordres": 0, "achat_eur": 0.0, "vente_eur": 0.0, "solde_eur": 0.0,
                    "part_volume": None, "raison": "aucune transaction reçue pour ce marché"}
        dt = FENETRES_MS[fenetre]
        a = v = 0.0
        n = 0
        for ts, buy, eur, _ in reversed(e.baleines):
            if ts < now - dt:
                break
            n += 1
            if buy:
                a += eur
            else:
                v += eur
        tot = sum(x[1] + x[2] for x in e.minutes if x[0] >= now - dt)
        et = etat_pression(a, v, n)
        return {"etat": et, "ordres": n, "achat_eur": round(a, 2), "vente_eur": round(v, 2), "solde_eur": round(a - v, 2),
                "part_volume": round((a + v) / tot, 4) if tot > 0 else None,
                "seuil_eur": round(e.seuil, 2), "seuil_calibre": e.calibre,
                "raison": None if et != "insuffisant" else f"moins de {ETAT_MIN_ORDRES} ordres baleines sur {fenetre}"}

    def avis_achat(self, mk: str, now: int, mode_decision: str) -> dict[str, Any]:
        """Avis EXPÉRIMENTAL sur un achat proposé par le moteur. `refuser` n'est vrai qu'en simulation, en mode
        « filtre_simulation », sur un marché en distribution. Jamais en réel ; jamais sans données."""
        p = self.pression(mk, now)
        aurait_refuse = p["etat"] == "distribution"
        refuser = aurait_refuse and self.mode == "filtre_simulation" and mode_decision == "simulation"
        avis = {"mode_filtre": self.mode, "etat_1h": p["etat"], "solde_1h_eur": p["solde_eur"], "ordres_1h": p["ordres"],
                "aurait_refuse": aurait_refuse, "refuse": refuser}
        if aurait_refuse:
            self.decisions.append({"ts": now, "marche": mk, "mode_decision": mode_decision, "refuse": refuser,
                                   "mode_filtre": self.mode, "solde_1h_eur": p["solde_eur"], "ordres_1h": p["ordres"],
                                   "prix": self.marches[mk].milieu if mk in self.marches else None})
        return avis

    def publication(self, now: int, max_marches: int = 40) -> dict[str, Any]:
        lignes: list[dict[str, Any]] = []
        for mk, e in self.marches.items():
            f = {k: self.pression(mk, now, k) for k in FENETRES_MS}
            if not any(x["ordres"] for x in f.values()) and not e.murs:
                continue
            murs = sorted((m for m in e.murs.values() if now - m["vu_ms"] <= 15_000), key=lambda m: -m["eur"])[:4]
            lignes.append({"marche": mk, "fenetres": f, "seuil_eur": round(e.seuil, 2), "seuil_calibre": e.calibre,
                           "ordres_observes": e.n_ordres, "plus_gros_ordre_eur": round(e.plus_gros_eur, 2),
                           "milieu": e.milieu,
                           "murs": [{**m, "distance": round(m["prix"] / e.milieu - 1, 5) if e.milieu else None,
                                     "duree_s": round((now - m["depuis_ms"]) / 1000)} for m in murs]})
        lignes.sort(key=lambda x: -(float(x["fenetres"]["24h"]["achat_eur"]) + float(x["fenetres"]["24h"]["vente_eur"])))
        return {"ts": now, "mode": self.mode, "transactions_recues": self.recus, "ordres_regroupes": self.ordres,
                "marches_suivis": len(self.marches), "marches": lignes[:max_marches],
                "evenements": list(self.evenements)[-200:][::-1], "decisions": list(self.decisions)[-100:][::-1],
                "parametres": {"quantile": QUANTILE, "plancher_eur": PLANCHER_EUR,
                               "plancher_non_calibre_eur": PLANCHER_NON_CALIBRE_EUR,
                               "ordres_pour_calibrer": MIN_ORDRES_CALIBRES, "mur_distance": MUR_DISTANCE,
                               "mur_multiple_mediane": MUR_MULTIPLE, "mur_plancher_eur": MUR_PLANCHER_EUR,
                               "etat_part": ETAT_PART, "etat_min_ordres": ETAT_MIN_ORDRES},
                "limites": ["Données publiques de Bitvavo seulement : aucune identité, aucun portefeuille, aucune donnée "
                            "d'autres plateformes ni de la blockchain.",
                            "Un « ordre » est reconstitué à partir de transactions au même horodatage et du même côté : "
                            "plusieurs ordres simultanés peuvent être fusionnés, un ordre découpé dans le temps compte "
                            "pour plusieurs.",
                            "Un mur retiré avant d'être atteint est un fait observé, pas la preuve d'une manipulation.",
                            "Les états accumulation / distribution sont des hypothèses : leur valeur prédictive n'est pas "
                            "démontrée (voir l'étude)."]}

    def restaurer(self, pub: dict[str, Any] | None) -> None:
        """Reprise après redémarrage : journal des événements et des décisions comparées ; les fenêtres glissantes sont
        reconstruites à partir des ordres baleines journalisés (aucune donnée inventée, rien n'est supprimé)."""
        if not pub:
            return
        for ev in reversed(pub.get("evenements") or []):
            self.evenements.append(ev)
            if ev.get("type") == "ordre_baleine":
                self.etat(ev["marche"]).baleines.append((int(ev["ts"]), ev["cote"] == "achat", float(ev["eur"]),
                                                         float(ev.get("prix") or 0)))
        for d in reversed(pub.get("decisions") or []):
            self.decisions.append(d)

    # ------------------------------------------------------------------ interne
    def _clore(self, e: EtatBaleines, o: _Ordre) -> None:
        self.ordres += 1
        e.n_ordres += 1
        seuil = e.seuil   # calculé sur les ordres ANTÉRIEURS (causal)
        e.histo[e.pos] = o.eur
        e.pos = (e.pos + 1) % TAILLE_HISTO
        if o.eur >= seuil:
            px = o.eur / o.q if o.q > 0 else 0.0
            e.baleines.append((o.ts, o.buy, o.eur, px))
            e.plus_gros_eur = max(e.plus_gros_eur, o.eur)
            self._evenement(e.marche, o.ts, "ordre_baleine", "achat" if o.buy else "vente", o.eur, px,
                            transactions=o.n, seuil_eur=round(seuil, 2), seuil_calibre=e.calibre)

    def _evenement(self, mk: str, ts: int, typ: str, cote: str, eur: float, prix: float, **extra: Any) -> None:
        self.evenements.append({"ts": int(ts), "marche": mk, "type": typ, "cote": cote, "eur": round(float(eur), 2),
                                "prix": prix, **extra})

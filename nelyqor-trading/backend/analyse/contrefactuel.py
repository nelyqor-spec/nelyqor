"""PATCH 28 — rentabilité CONTREFACTUELLE d'un achat refusé (observation seule, aucune décision).

Question posée : « si le robot avait acheté ce signal refusé, aurait-il gagné de l'argent APRÈS tous les coûts ? »
La classe « hausse réelle » du journal des opportunités manquées répond à une autre question (le prix a-t-il monté,
à l'un des contrôles, d'au moins le coût aller-retour ?) : elle prend le MEILLEUR des trois relevés, ignore le stop
et suppose une vente au meilleur moment. Elle surestime donc les occasions manquées.

Règles, fixées AVANT de regarder les résultats (aucune n'est ajustée ensuite) :
- achat au prix EXÉCUTABLE du moment du refus (meilleure offre de vente si connue, sinon dernier prix + demi-écart),
  majoré du glissement ; frais preneur Bitvavo à l'achat et à la vente ;
- stop initial du moteur : 2,5 ATR (14 bougies 1 h) sous le prix d'achat, calculé avec les bougies CONNUES au moment
  du refus ; il n'est jamais abaissé ;
- chemin du prix : bougies 5 min RÉELLES de Bitvavo (plus haut, plus bas) ; une bougie qui touche le stop vend au stop
  (ou à l'ouverture si elle s'ouvre déjà dessous), moins le demi-écart et le glissement ; si une bougie touche le stop,
  le stop est supposé touché AVANT tout plus haut de la même bougie (hypothèse prudente) ;
- trois sorties comparées : horizon 60 min, horizon 240 min (horizon de JUGEMENT, le même pour tous), stop suiveur
  (plus haute clôture − 2,5 ATR, relevé seulement à la clôture, jamais baissé) borné à 240 min ;
- bougies manquantes sur la période : « non évaluable » (jamais de prix imputé).
La sortie propre à chaque stratégie (invalidation de la thèse) n'est pas reproductible ici : elle n'est pas simulée.
"""
from __future__ import annotations

import math
from typing import Any

import numpy as np
import pandas as pd

FRAIS = 0.0025
DEMI_ECART = 0.0005
GLISSEMENT = 0.001
K_STOP = 2.5
PAS_5M = 300_000
SORTIES = {"horizon_60": 60, "horizon_240": 240, "suiveur_240": 240}
SORTIE_JUGEMENT = "horizon_240"


def atr_1h(df: pd.DataFrame | None, n: int = 14) -> float | None:
    """ATR (moyenne simple des vrais intervalles) des n dernières bougies 1 h CLÔTURÉES connues."""
    if df is None or len(df) < n + 1:
        return None
    h, lo, c = (df[k].to_numpy(float)[-(n + 1):] for k in ("high", "low", "close"))
    tr = np.maximum(h[1:] - lo[1:], np.maximum(abs(h[1:] - c[:-1]), abs(lo[1:] - c[:-1])))
    v = float(tr.mean())
    return v if math.isfinite(v) and v > 0 else None


def stop_initial(prix_achat: float, atr: float | None, k: float = K_STOP) -> float | None:
    if atr is None or not prix_achat or prix_achat <= 0:
        return None
    s = prix_achat - k * atr
    return s if s > 0 else None


def _net(achat: float, vente: float, frais: float) -> float:
    return vente * (1 - frais) / (achat * (1 + frais)) - 1


def simuler(prix_achat: float, t_ms: int, barres: pd.DataFrame | None, stop: float | None, atr: float | None,
            frais: float = FRAIS, demi_ecart: float = DEMI_ECART, glissement: float = GLISSEMENT,
            prix_executable: bool = True) -> dict[str, Any]:
    """Résultat après frais de chaque sortie. `prix_achat` : meilleure offre de vente (prix_executable=True) ou
    dernier prix (on ajoute alors le demi-écart). `barres` : bougies 5 min (index = ouverture en ms)."""
    if not prix_achat or prix_achat <= 0 or stop is None or barres is None or not len(barres):
        return {"statut": "non évaluable", "raison": "prix, stop ou bougies 5 min indisponibles"}
    achat = prix_achat * (1 + (0 if prix_executable else demi_ecart)) * (1 + glissement)
    cout_vente = (1 - demi_ecart) * (1 - glissement)
    debut = (int(t_ms) // PAS_5M) * PAS_5M                       # bougie qui contient le refus : incluse (prudent)
    out: dict[str, Any] = {"statut": "évalué", "prix_achat_executable": round(achat, 12), "stop": stop,
                           "sorties": {}}
    idx = barres.index.to_numpy(np.int64)
    for nom, h_min in SORTIES.items():
        fin = int(t_ms) + h_min * 60_000
        sel = barres[(idx >= debut) & (idx < fin)]
        attendu = -(-(fin - debut) // PAS_5M)                    # bougies 5 min qui couvrent toute la période
        if len(sel) < attendu:
            out["sorties"][nom] = {"statut": "non évaluable", "raison": f"bougies 5 min manquantes ({len(sel)}/{attendu})"}
            continue
        s = float(stop)
        plus_haut = -math.inf
        vente, motif = None, "horizon"
        for _t, b in sel.iterrows():
            o, lo, c = float(b["open"]), float(b["low"]), float(b["close"])
            if lo <= s:
                vente, motif = min(o, s) * cout_vente, "stop"
                break
            plus_haut = max(plus_haut, c)
            if nom.startswith("suiveur") and atr:
                s = max(s, plus_haut - K_STOP * atr)              # relevé à la clôture, jamais baissé
        if vente is None:
            vente = float(sel["close"].iloc[-1]) * cout_vente
        meilleur = float(sel["high"].max()) * cout_vente
        out["sorties"][nom] = {"statut": "évalué", "sortie": motif, "prix_vente": round(vente, 12),
                               "net": round(_net(achat, vente, frais), 6),
                               "meilleur_net_possible": round(_net(achat, meilleur, frais), 6)}
    j = out["sorties"].get(SORTIE_JUGEMENT, {})
    out["net_jugement"] = j.get("net")
    out["occasion_rentable"] = None if j.get("net") is None else bool(j["net"] > 0)
    return out


def p_binomiale(k: int, n: int, p: float = 0.5) -> float | None:
    """Probabilité (bilatérale, exacte) d'observer un écart à p au moins aussi grand que k/n par pur hasard."""
    if n <= 0:
        return None
    pk = [math.comb(n, i) * p ** i * (1 - p) ** (n - i) for i in range(n + 1)]
    seuil = pk[k] * (1 + 1e-9)
    return round(min(1.0, sum(x for x in pk if x <= seuil)), 4)


def agreger(lignes: list[dict[str, Any]]) -> dict[str, Any]:
    """Synthèse d'une liste de résultats `simuler` : par sortie, nombre évalué, gagnants après frais, moyenne,
    médiane, total sur 100 € par signal, t et probabilité binomiale de la part de gagnants (hasard = 50 %)."""
    res: dict[str, Any] = {"n": len(lignes), "evalues": sum(1 for x in lignes if x.get("statut") == "évalué"),
                           "sorties": {}}
    for nom in SORTIES:
        nets = np.array([x["sorties"][nom]["net"] for x in lignes if x.get("statut") == "évalué"
                         and (x["sorties"].get(nom) or {}).get("net") is not None], float)
        if not len(nets):
            res["sorties"][nom] = {"n": 0}
            continue
        g = int((nets > 0).sum())
        t = (float(nets.mean() / (nets.std(ddof=1) / math.sqrt(len(nets)))) if len(nets) > 2 and nets.std(ddof=1) > 0
             else None)
        stops = sum(1 for x in lignes if x.get("statut") == "évalué"
                    and (x["sorties"].get(nom) or {}).get("sortie") == "stop")
        res["sorties"][nom] = {"n": len(nets), "gagnants": g, "part_gagnants": round(g / len(nets), 4),
                               "net_moyen": round(float(nets.mean()), 6), "net_median": round(float(np.median(nets)), 6),
                               "resultat_pour_100_eur_par_signal": round(float(nets.sum()) * 100, 2),
                               "stops_touches": stops, "t": round(t, 2) if t is not None else None,
                               "p_hasard_part_gagnants": p_binomiale(g, len(nets))}
    j = res["sorties"].get(SORTIE_JUGEMENT, {})
    res["conclusion"] = (
        "aucun signal évaluable" if not j.get("n") else
        f"trop peu de signaux évalués ({j['n']} < 30) : aucune conclusion possible" if j["n"] < 30 else
        "occasions rentables en moyenne après frais (à confirmer sur de nouvelles données)"
        if j["net_moyen"] > 0 and (j.get("t") or 0) > 2 else
        "pas d'occasion rentable démontrée : refuser ces signaux n'a pas coûté d'argent mesurable")
    return res


def preparer(e: dict[str, Any], prix: float, m: str, t: int, f: Any) -> pd.DataFrame | None | bool:
    """Stop (ATR relu si absent) et bougies d'une entrée. Renvoie False tant que les données sont en cours de
    relecture, sinon les bougies (None si définitivement indisponibles : le résultat sera « non évaluable »)."""
    if e.get("stop_contrefactuel") is None:
        a = f.atr(m, t)
        if a is not None:
            e["atr_1h"], e["stop_contrefactuel"], e["atr_relu"] = a, stop_initial(prix, a), True
        elif not f.abandon(m, t):
            return False
    b = f.barres(m, t)
    if b is None and not f.abandon(m, t):
        return False
    return b


class Fournisseur:
    """Bougies RÉELLES pour le contrefactuel : tampon 5 min du moteur (120 h) d'abord ; pour un refus plus ancien,
    bougies 5 min et 1 h PUBLIQUES de Bitvavo relues pour la seule période utile (quelques requêtes par cycle,
    jamais imputées). Un marché illisible après 3 tentatives est déclaré « non évaluable »."""

    MAX_ECHECS = 3

    def __init__(self, tampon: Any, horaires: Any) -> None:
        self.tampon = tampon                    # marché -> DataFrame 5 min (ou None)
        self.horaires = horaires                # marché -> DataFrame 1 h (ou None)
        self.cache_5m: dict[tuple[str, int], pd.DataFrame] = {}
        self.cache_atr: dict[tuple[str, int], float | None] = {}
        self.echecs: dict[tuple[str, int], int] = {}
        self.a_relire: dict[tuple[str, int], None] = {}

    @staticmethod
    def periode(t_ms: int) -> tuple[int, int]:
        debut = int(t_ms) // PAS_5M * PAS_5M
        return debut, int(t_ms) + SORTIES[SORTIE_JUGEMENT] * 60_000

    def barres(self, m: str, t_ms: int) -> pd.DataFrame | None:
        debut, fin = self.periode(t_ms)
        df = self.tampon(m)
        if df is not None and len(df) and int(df.index[0]) <= debut and int(df.index[-1]) + PAS_5M >= fin:
            return df
        c = self.cache_5m.get((m, debut))
        if c is None and not self.abandon(m, t_ms):
            self.a_relire[(m, int(t_ms))] = None
        return c

    def atr(self, m: str, t_ms: int) -> float | None:
        k = (m, int(t_ms))
        if k in self.cache_atr:
            return self.cache_atr[k]
        df = self.horaires(m)
        if df is not None and len(df):
            avant = df[df.index.astype("int64") + 3_600_000 <= int(t_ms)]          # bougies CLOSES avant le refus
            if len(avant) >= 15 and int(avant.index[-1]) + 2 * 3_600_000 >= int(t_ms):
                return atr_1h(avant)
        if not self.abandon(m, t_ms):
            self.a_relire[k] = None
        return None

    def abandon(self, m: str, t_ms: int) -> bool:
        return self.echecs.get((m, int(t_ms)), 0) >= self.MAX_ECHECS

    async def relire(self, rest: Any, max_requetes: int = 6) -> int:
        """Relit au plus `max_requetes` périodes manquantes (bougies 5 min, puis 1 h pour l'ATR)."""
        n = 0
        for k in list(self.a_relire)[:max(0, max_requetes // 2)]:
            m, t = k
            debut, fin = self.periode(t)
            try:
                rows = await rest.candles(m, "5m", limit=60, start=debut, end=fin + PAS_5M)
                h = await rest.candles(m, "1h", limit=16, end=int(t) // 3_600_000 * 3_600_000)
                n += 2
            except Exception:  # noqa: BLE001 — un échec compte ; au 3e, la période est déclarée non évaluable
                self.echecs[k] = self.echecs.get(k, 0) + 1
                n += 1
                continue
            del self.a_relire[k]
            if rows:
                df = pd.DataFrame([[float(x) for x in r[1:6]] for r in rows],
                                  columns=["open", "high", "low", "close", "volume"],
                                  index=pd.Index([int(r[0]) for r in rows], dtype="int64")).sort_index()
                self.cache_5m[(m, debut)] = df[~df.index.duplicated(keep="last")]
            if h:
                dh = pd.DataFrame([[float(x) for x in r[1:6]] for r in h], columns=["open", "high", "low", "close", "volume"],
                                  index=pd.Index([int(r[0]) for r in h], dtype="int64")).sort_index()
                dh = dh[dh.index + 3_600_000 <= int(t)]
                self.cache_atr[k] = atr_1h(dh)
            else:
                self.cache_atr[k] = None
            if not rows:
                self.echecs[k] = self.MAX_ECHECS          # aucune bougie publiée : non évaluable
        if len(self.cache_5m) > 2000:                    # mémoire bornée
            for cle in list(self.cache_5m)[:500]:
                del self.cache_5m[cle]
        return n

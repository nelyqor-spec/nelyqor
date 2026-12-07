"""PATCH 23 (détection active) — banc de SCÉNARIOS du moteur COMPLET, ancien contre nouveau, à l'identique.

Données SYNTHÉTIQUES (chemins de prix scénarisés à la seconde) : ce banc mesure la MÉCANIQUE du moteur (moment des
décisions, réactivité, ventes, doublons, résistance aux coupures, latence, CPU, mémoire), PAS une rentabilité. Les
chiffres de résultat qu'il produit ne sont en aucun cas une preuve de rentabilité (voir les études sur données réelles).

Configurations comparées sur le MÊME scénario et la MÊME sonde d'entrée :
- ancien  : décision sur bougies 1 h clôturées (« horaire »), sans réactivité (comportement d'avant le patch 23) ;
- nouveau : séries glissantes (bougies 5 min clôturées) + réactivité événementielle (WebSocket, réévaluation immédiate).

Sonde d'entrée PRÉ-ENREGISTRÉE (identique pour les deux ; elle remplace la garde statistique, qui ne passerait jamais
sur des données synthétiques — SEULE la mécanique est mesurée) : achat de 10 € si la dernière clôture de la série de
décision dépasse le plus haut des 24 bougies précédentes de 0,2 % (cassure), OU si elle remonte d'au moins 3 % depuis le
plus bas des 6 dernières bougies après une chute d'au moins 6 % depuis le plus haut des 30 dernières (rebond).
Stop : 3 % sous le prix de décision (règle de protection ordinaire du moteur ; ventes par le stop et la surveillance).
"""
from __future__ import annotations

import resource
import time
from collections.abc import Callable
from decimal import Decimal
from typing import Any

import numpy as np

from backend.core.clock import FakeClock
from backend.core.config import Settings
from backend.portfolio.decision import Proposal
from backend.runner import Engine
from backend.storage.db import Database
from tests.conftest import BTC_RAW, STATE_KEY

S = 1000
M = 60_000
H = 3_600_000
JOUR = 1_770_000_000_000 // (24 * H) * (24 * H) + 24 * H
HIST_H = 400
DEBUT = JOUR + 10 * H                    # 10:00:00 : début des scénarios
DUREE_S = 90 * 60                        # 90 minutes de scénario
FRAIS = 0.0025

Chemin = Callable[[np.ndarray], np.ndarray]   # secondes depuis 10:00 -> multiplicateur de prix


def _rampe(s: np.ndarray, t0: float, t1: float, de: float, a: float) -> np.ndarray:
    """Multiplicateur qui passe linéairement de `de` à `a` entre t0 et t1 (secondes), constant hors de l'intervalle."""
    x = np.clip((s - t0) / max(1e-9, t1 - t0), 0, 1)
    return de + (a - de) * x


def _composer(*segments: tuple[float, float, float]) -> Chemin:
    """Segments successifs (t0, t1, variation relative) : chaque segment multiplie le niveau atteint."""
    def f(s: np.ndarray) -> np.ndarray:
        m = np.ones_like(s, dtype=float)
        for t0, t1, v in segments:
            m *= _rampe(s, t0, t1, 1.0, 1.0 + v)
        return m
    return f


SCENARIOS: dict[str, dict[str, Any]] = {
    "chute_puis_rebond": {"chemins": {"BTC-EUR": _composer((300, 1500, -0.08), (2100, 3300, 0.065))},
                          "opportunite": {"BTC-EUR": 2100}},
    "fausse_reprise_puis_chute": {"chemins": {"BTC-EUR": _composer((300, 1200, -0.07), (1500, 1900, 0.03),
                                                                   (2200, 3300, -0.07))},
                                  "opportunite": {}},
    "hausse_rapide_quelques_secondes": {"chemins": {"BTC-EUR": _composer((1200, 1205, 0.02))},
                                        "opportunite": {"BTC-EUR": 1200}},
    "cassure_de_resistance": {"chemins": {"BTC-EUR": lambda s: (1 + 0.004 * np.sin(s / 240.0)) *
                                          _rampe(s, 2400, 2700, 1.0, 1.04)},
                              "opportunite": {"BTC-EUR": 2400}},
    "longue_tendance_haussiere": {"chemins": {"BTC-EUR": _composer((0, 5400, 0.09))},
                                  "opportunite": {"BTC-EUR": 0}},
    "retournement_baissier_brutal": {"chemins": {"BTC-EUR": _composer((300, 900, 0.04), (2400, 2520, -0.08))},
                                     "opportunite": {"BTC-EUR": 300}},
    "opportunites_a_des_heures_differentes": {
        "chemins": {"BTC-EUR": _composer((420, 600, 0.04)), "ETH-EUR": _composer((1860, 2040, 0.04)),
                    "SOL-EUR": _composer((3120, 3300, 0.04))},
        "opportunite": {"BTC-EUR": 420, "ETH-EUR": 1860, "SOL-EUR": 3120}},
    "interruption_websocket": {"chemins": {"BTC-EUR": _composer((1320, 1500, 0.04))},
                               "opportunite": {"BTC-EUR": 1320}, "coupure_ws": (1200, 1800)},
    "volatilite_extreme": {"chemins": {"BTC-EUR": lambda s: np.exp(0.03 * np.sin(s / 37.0) + 0.02 * np.sin(s / 11.0))},
                           "opportunite": {}},
    "marche_sans_opportunite": {"chemins": {"BTC-EUR": lambda s: 1 + 0.0005 * np.sin(s / 90.0)},
                                "opportunite": {}},
}
MARCHES = ("BTC-EUR", "ETH-EUR", "SOL-EUR")


class MarcheSeconde:
    """Faux Bitvavo public : un chemin de prix à la SECONDE par marché (historique calme + scénario). Bougies 1 h,
    5 min et 1 min servies jusqu'à l'instant présent seulement ; le carnet suit le prix courant."""

    def __init__(self, clock: FakeClock, scenario: dict[str, Any], graine: int = 11) -> None:
        self.clock = clock
        self.t0 = JOUR - HIST_H * H
        n = (DEBUT + DUREE_S * S + 2 * H - self.t0) // S
        rng = np.random.default_rng(graine)
        self.px: dict[str, np.ndarray] = {}
        s = (np.arange(n, dtype=np.int64) * S + self.t0 - DEBUT) / S
        for k, mk in enumerate(MARCHES):
            base = 100.0 * (1 + k) * np.exp(np.cumsum(rng.normal(0, 0.00001, n)))
            f = scenario["chemins"].get(mk)
            mult = f(np.maximum(s, 0)) if f is not None else np.ones(n)
            mult = np.where(s < 0, 1.0, mult)
            self.px[mk] = base * mult
        self.markets_raw = [{**BTC_RAW, "market": mk, "base": mk.split("-")[0]} for mk in MARCHES]

    def i(self) -> int:
        return (self.clock.now_ms() - self.t0) // S

    def prix(self, mk: str) -> float:
        return float(self.px[mk][self.i()])

    async def time(self) -> int:
        return int(self.clock.now_ms())

    async def markets(self) -> list[dict[str, Any]]:
        return self.markets_raw

    async def ticker_book(self) -> list[dict[str, Any]]:
        return [{"market": mk, "bid": f"{self.prix(mk) * 0.9999:.6f}", "bidSize": "50",
                 "ask": f"{self.prix(mk) * 1.0001:.6f}", "askSize": "50", "timestamp": self.clock.now_ms()}
                for mk in MARCHES]

    async def ticker_24h(self) -> list[dict[str, Any]]:
        return [{"market": mk, "last": f"{self.prix(mk):.6f}", "volumeQuote": "5000000"} for mk in MARCHES]

    async def candles(self, market: str, interval: str, limit: int = 500, start: int | None = None,
                      end: int | None = None, **k: Any) -> list[list[Any]]:
        pas = {"1h": H, "5m": 300_000, "1m": M}.get(interval, 300_000)
        n = pas // S
        fin = (self.clock.now_ms() - self.t0) // pas * pas     # bougies CLÔTURÉES seulement
        deb = max(0, fin - limit * pas)
        if start is not None:
            deb = max(deb, (start - self.t0) // pas * pas)
        p = self.px[market][deb // S: fin // S]
        k_ = len(p) // n
        if k_ == 0:
            return []
        g = p[: k_ * n].reshape(k_, n)
        out = [[self.t0 + deb + j * pas, f"{g[j, 0]:.6f}", f"{g[j].max():.6f}", f"{g[j].min():.6f}",
                f"{g[j, -1]:.6f}", "1000"] for j in range(k_)]
        if end is not None:
            out = [r for r in out if r[0] < end]
        return out[-limit:]


def _sonde(seuils: dict[str, Any]) -> Callable[..., list[Proposal]]:
    def entree(info: Any, st: Any, df: Any, *a: Any, df_signal: Any = None, **k: Any) -> list[Proposal]:
        dfs = df_signal if df_signal is not None else df
        c = dfs["close"].to_numpy(float)
        h = dfs["high"].to_numpy(float)
        lo = dfs["low"].to_numpy(float)
        if len(c) < 31:
            return [Proposal(info.market, "attendre", "-", reasons=["historique court"])]
        cassure = c[-1] > h[-25:-1].max() * 1.002
        creux = lo[-6:].min()
        rebond = c[-1] >= creux * 1.03 and creux <= h[-30:].max() * 0.94
        if cassure or rebond:
            return [Proposal(info.market, "acheter", "sonde", amount_quote=Decimal("10"),
                             details={"stop": float(c[-1]) * 0.97},
                             reasons=["cassure du plus haut de 24 bougies" if cassure else "rebond après chute"])]
        return [Proposal(info.market, "attendre", "-", reasons=["aucun signal d'entrée"])]
    return entree


async def executer(tmp_path: Any, nom: str, version: str) -> dict[str, Any]:
    """Déroule un scénario (90 min) avec l'ancien ou le nouveau moteur ; renvoie les mesures."""
    sc = SCENARIOS[nom]
    clock = FakeClock(JOUR + 9 * H + 50 * M)
    cadence, reactivite = ("horaire", "arret") if version == "ancien" else ("glissante", "evenementielle")
    s = Settings(db_path=tmp_path / f"{nom}_{version}.db", role="engine", real_trading_server_flag=False,
                 secrets_dir=tmp_path, cadence_decision=cadence, reactivite=reactivite)
    db = Database(s.db_path)
    rest = MarcheSeconde(clock, sc)
    eng = Engine(s, db, rest, clock, state_key=STATE_KEY)
    eng.start()
    eng.decider.evaluate_entry = _sonde({})   # type: ignore[method-assign]
    while clock.now_ms() < DEBUT - 2 * M:            # historique chargé, cycles normaux
        await eng.step()
        clock.advance(M)
    for mk in MARCHES:
        eng.hf.etat(mk).charger_historique(await rest.candles(mk, "1m", limit=300))
    clock.advance(DEBUT - clock.now_ms())
    coupure = sc.get("coupure_ws")
    rss0 = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    cpu0 = time.process_time()
    erreurs = 0
    equite: list[float] = []
    for sec in range(DUREE_S):
        ws_ok = not (coupure and coupure[0] <= sec < coupure[1])
        if ws_ok:
            for mk in MARCHES:
                eng.hf_transaction(mk, clock.now_ms() - 40, rest.prix(mk), 0.5, "buy")
            if reactivite == "evenementielle":
                eng.marquer_changements()
                await eng.traiter_reactif()
        if sec % 5 == 0:                                  # boucle principale (production : toutes les 5 s)
            await eng.step()
            erreurs += eng.derniere_erreur is not None
        if sec % 60 == 0:
            equite.append(_valeur(eng, rest))
        clock.advance(S)
    cpu = time.process_time() - cpu0
    eng.publier_reactivite()
    return _mesures(eng, rest, sc, nom, version, cpu, rss0, erreurs, equite)


def _valeur(eng: Engine, rest: MarcheSeconde) -> float:
    gain = 0.0
    for f in eng.db.q("SELECT market, side, amount, price, fee_eur FROM fills WHERE mode='simulation'"):
        q, p, fee = float(f["amount"]), float(f["price"]), float(f["fee_eur"] or 0)
        gain += (-q * p if f["side"] == "buy" else q * p) - fee
        if f["side"] == "buy":
            gain += q * rest.prix(f["market"])
        else:
            gain -= q * rest.prix(f["market"])
    return gain


def _mesures(eng: Engine, rest: MarcheSeconde, sc: dict[str, Any], nom: str, version: str, cpu: float,
             rss0: int, erreurs: int, equite: list[float]) -> dict[str, Any]:
    from backend.analyse.reactif import quantile
    from backend.api.activite import cycles
    fills = [dict(r) for r in eng.db.q("SELECT market, side, ts, price FROM fills WHERE mode='simulation' ORDER BY ts")]
    achats = [f for f in fills if f["side"] == "buy"]
    ventes = [f for f in fills if f["side"] == "sell"]
    # doublon = deux achats du même marché à moins de 60 s (un même signal exécuté deux fois) ; un renfort plus tardif
    # d'une position ouverte (règle existante du cycle normal) est compté à part
    paires = [(a, b) for a, b in zip(achats, achats[1:]) if a["market"] == b["market"]]
    doublons = sum(1 for a, b in paires if int(b["ts"]) - int(a["ts"]) < M)
    renforts = sum(1 for a, b in paires if int(b["ts"]) - int(a["ts"]) >= M)
    cyc, _ = cycles(eng.db, "simulation")
    faux = sum(1 for c in cyc if c["cloture_ms"] is not None and c["resultat_eur"] < 0)
    premat = 0
    for v in ventes:
        j = (int(v["ts"]) - rest.t0) // S
        futur = rest.px[v["market"]][j: j + 30 * 60]
        premat += bool(len(futur) and futur.max() > float(v["price"]) * 1.02)
    manquees, delais = 0, []
    for mk, t in sc.get("opportunite", {}).items():
        b = [a for a in achats if a["market"] == mk and DEBUT + t * S - 5 * M <= int(a["ts"]) <= DEBUT + t * S + 15 * M]
        if b:                                             # captée = achat entre -5 min et +15 min du début du mouvement
            delais.append((int(b[0]["ts"]) - (DEBUT + t * S)) / 1000)
        else:
            manquees += 1
    eq = np.array(equite or [0.0])
    pic = np.maximum.accumulate(eq)
    lat = list(eng.lat_interne_ms)
    rv = eng.db.kv_get("reactivite") or {}
    return {"scenario": nom, "version": version, "achats": len(achats), "ventes": len(ventes),
            "minutes_achat": [((int(a["ts"]) - DEBUT) // 1000) for a in achats], "secondes_ventes": [((int(v["ts"]) - DEBUT) // 1000) for v in ventes], "doublons": doublons, "renforts": renforts,
            "resultat_net_eur": round(_valeur(eng, rest), 4), "perte_max_eur": round(float((pic - eq).max()), 4),
            "faux_signaux": faux, "ventes_prematurees": premat, "opportunites": len(sc.get("opportunite", {})),
            "opportunites_manquees": manquees, "delai_detection_s": delais,
            "latence_interne_ms": {"p50": quantile(lat, 0.5), "p95": quantile(lat, 0.95), "p99": quantile(lat, 0.99),
                                   "n": len(lat)},
            "duree_evaluation_ms_p95": (rv.get("duree_evaluation_ms") or {}).get("p95"),
            "cpu_s": round(cpu, 2), "rss_mo": round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024, 1),
            "rss_croissance_mo": round((resource.getrusage(resource.RUSAGE_SELF).ru_maxrss - rss0) / 1024, 1),
            "erreurs_boucle": erreurs}

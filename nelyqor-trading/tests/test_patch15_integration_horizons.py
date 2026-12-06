"""PATCH 15 (contre-expertise) — intégration des horizons dans le MOTEUR, de bout en bout, sur une base de TEST.

1. Sans autorisation (configuration livrée) : la chaîne en 12 étapes tourne, les opportunités sont observées, rien
   n'est acheté.
2. Avec une stratégie de TEST contrôlée et autorisée UNIQUEMENT dans ce test : achat simulé par le pipeline normal,
   métadonnées d'horizon, thèse rattachée à l'intention, stop confirmé, vente au stop, comptabilité exacte.
Aucune stratégie n'est autorisée dans la configuration du portefeuille principal."""
from __future__ import annotations

from decimal import Decimal as D

import numpy as np
import pandas as pd

from backend.core.clock import FakeClock
from backend.portfolio.decision import DecisionEngine
from backend.portfolio.observation import ObservateurHorizons
from backend.strategies.base import Signals
from backend.strategies.cycle import Regles
from backend.strategies.horizons import STRATEGIES_AUTORISEES, Horizon
from tests.test_maj_strategies import trend_df
from tests.test_resilience import make_engine

H = 3_600_000


def essai(df: pd.DataFrame) -> Signals:
    n = len(df)
    e = np.arange(n) % 30 == 0
    e[-1] = True
    return Signals(e, np.zeros(n, bool), np.full(n, 0.8), 24)


def _moteur(tmp_path, autorisees):
    clock = FakeClock(1_770_000_000_000)
    eng, db = make_engine(tmp_path, clock)
    n = 1200
    df = trend_df(n, drift=0.006, seed=11, start=(clock.now_ms() // H - n) * H)
    df = df * (50000 / float(df["close"].iloc[-1]))
    df["volume"] = 1000.0
    eng.rest.df = df
    eng.decider = DecisionEngine([], eng.limits, eng.fee_taker, eng.fee_maker)   # aucune stratégie classique
    eng.strategies = eng.decider.strategies
    eng.rest.markets_raw = eng.rest.markets_raw[:1]
    hz = {"moyen": Horizon("moyen terme", "1h", "1h", H, Regles(), {"essai": essai})}
    eng._obs_h = ObservateurHorizons(eng.limits, autorisees, horizons=hz)
    return eng, db, clock, df


async def test_observation_sans_autorisation_aucun_achat(tmp_path):
    assert STRATEGIES_AUTORISEES == frozenset()
    eng, db, clock, _ = _moteur(tmp_path, frozenset())
    await eng.step()
    assert db.one("SELECT COUNT(*) n FROM fills")["n"] == 0
    etat = db.kv_get("observation_horizons")
    an = etat["derniere_analyse"]["marches"]["BTC-EUR"]
    assert [e["etape"] for e in an["etapes"]][:4] == [1, 2, 3, 4]
    assert an["conclusion"].startswith(("OBSERVATION", "aucun investissement"))
    assert etat["observees"] and all(not o["achete"] for o in etat["observees"])
    assert etat["strategies_autorisees"] == []


async def test_strategie_de_test_autorisee_achat_protection_vente_comptabilite(tmp_path):
    eng, db, clock, df = _moteur(tmp_path, frozenset({"essai"}))
    await eng.step()
    fills = db.q("SELECT * FROM fills WHERE mode='simulation' ORDER BY ts")
    assert len(fills) == 1 and fills[0]["side"] == "buy", [dict(r) for r in db.q("SELECT * FROM decisions")]
    meta = db.kv_get("position_meta_simulation")["BTC-EUR"]
    assert meta["cle_horizon"] == "moyen" and meta["strategy"] == "essai" and meta["intent_id"] == fills[0]["intent_id"]
    ouv = db.kv_get("positions_ouvertures")[-1]
    assert ouv["intent_id"] == fills[0]["intent_id"] and ouv["statut"].startswith("intention_acceptee")
    clock.advance(61_000)
    await eng.step()
    prot = db.kv_get("protections_simulation")["BTC-EUR"]
    assert prot["protege"], prot
    # renforcement impossible ici (position détenue) ; les métadonnées d'origine restent intactes
    assert db.kv_get("position_meta_simulation")["BTC-EUR"]["entry_ts"] == meta["entry_ts"]
    stop = D(prot["declencheur"])
    eng.rest.df = df * (float(stop) * 0.97 / float(df["close"].iloc[-1]))
    clock.advance(61_000)
    await eng.step()
    fills = db.q("SELECT * FROM fills WHERE mode='simulation' ORDER BY ts")
    assert [f["side"] for f in fills] == ["buy", "sell"]
    buy, sell = fills
    led = eng._ledger("simulation")
    attendu = D(100) - D(buy["amount"]) * D(buy["price"]) - D(buy["fee_eur"]) + D(sell["amount"]) * D(sell["price"]) \
        - D(sell["fee_eur"])
    assert abs(led.s.cash["EUR"] - attendu) < D("0.000001")
    assert not eng.held_positions("simulation") and led.s.realized_eur < 0


def test_metadonnees_jamais_ecrasees_par_un_renforcement():
    from backend.portfolio.decision import Proposal
    from backend.runner import Engine
    meta: dict = {}
    p1 = Proposal("BTC-EUR", "acheter", "a", details={"stop": 90, "horizon": "moyen terme", "cle_horizon": "moyen"})
    p2 = Proposal("BTC-EUR", "acheter", "b", details={"stop": 95})
    Engine._noter_entree(meta, "BTC-EUR", 1000, p1, "i-1")
    Engine._noter_entree(meta, "BTC-EUR", 2000, p2, "i-2")
    m = meta["BTC-EUR"]
    assert m["entry_ts"] == 1000 and m["strategy"] == "a" and m["stop"] == "90" and m["intent_id"] == "i-1"
    assert m["renforts"] == [{"entry_ts": 2000, "strategy": "b", "stop": "95", "intent_id": "i-2"}]

"""Regression fixtures for the observed-at lower bound (UTC, candle-only)."""
from dataclasses import replace
from unittest import TestCase

import numpy as np
import pandas as pd

from backend.portfolio.observation import evaluer_issues
from backend.strategies.base import Signals
from backend.strategies.horizons import HORIZONS

MIN = 60_000
BAR = 15 * MIN
MARKET = "TEST-EUR"
NAME = "synthetic"


def replay(obs_minute, *, missing=(), end=36, limit=False, latency=1):
    df = pd.DataFrame(
        {"open": 100.0, "high": 101.0, "low": 99.0, "close": 100.0, "volume": 1.0},
        index=np.arange(end, dtype=np.int64) * BAR + 7 * 60 * MIN,
    )
    df.loc[11 * 60 * MIN, ["open", "low"]] = [102.0, 98.0]
    if 11 * 60 * MIN + BAR in df.index:
        df.loc[11 * 60 * MIN + BAR, ["open", "low"]] = [104.0, 100.0]
    for minute in missing:
        df = df.drop(minute * MIN)

    def signals(data):
        return Signals(np.zeros(len(data), bool), np.zeros(len(data), bool), np.ones(len(data)), 2)

    base = HORIZONS["court"]
    rules = replace(base.regles, frais=0.0, frais_maker=0.0, demi_ecart=0.0, glissement=0.0,
                    ordre="limite" if limit else "marche", ttl=1, latence=latency)
    horizon = replace(base, regles=rules, strategies={NAME: signals})
    item = {"marche": MARKET, "horizon": "court", "strategie": NAME, "unite": "15m",
            "ts_signal": (10 * 60 + 45) * MIN, "ts_obs": obs_minute * MIN, "issue": None}
    state = {"observees": [item]}
    count = evaluer_issues(state, MARKET, {"15m": df}, {"court": horizon})
    return count, item["issue"]


class ObservationTiming(TestCase):
    def test_delayed_observation_prices_from_1115_not_1100(self):
        count, issue = replay(11 * 60 + 3)
        self.assertEqual(count, 1)
        self.assertAlmostEqual(issue["net"], 100 / 104 - 1)
        self.assertEqual(issue["ts_bougie_entree"], (11 * 60 + 15) * MIN)

    def test_observation_at_boundary_keeps_the_1100_open(self):
        count, issue = replay(11 * 60)
        self.assertEqual(count, 1)
        self.assertAlmostEqual(issue["net"], 100 / 102 - 1)
        self.assertEqual(issue["ts_bougie_entree"], 11 * 60 * MIN)

    def test_missing_1115_uses_next_available_open(self):
        count, issue = replay(11 * 60 + 3, missing=(11 * 60 + 15,))
        self.assertEqual(count, 1)
        self.assertEqual(issue["ts_bougie_entree"], (11 * 60 + 30) * MIN)

    def test_limit_cannot_fill_from_prior_candle_low(self):
        self.assertEqual(replay(11 * 60 + 3, limit=True), (0, None))

    def test_limit_can_fill_on_an_admissible_candle(self):
        count, issue = replay(11 * 60, limit=True)
        self.assertEqual(count, 1)
        self.assertEqual(issue["ts_bougie_entree"], 11 * 60 * MIN)

    def test_degraded_latency_starts_at_observation(self):
        count, issue = replay(11 * 60 + 3, latency=2)
        self.assertEqual(count, 1)
        self.assertEqual(issue["ts_bougie_entree"], (11 * 60 + 30) * MIN)

    def test_pending_when_no_admissible_open_is_available(self):
        self.assertEqual(replay(11 * 60 + 3, end=17), (0, None))

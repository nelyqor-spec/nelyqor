"""PATCH 16 — causalité vérifiée par INVARIANCE AU PRÉFIXE : un signal, un régime ou une estimation calculés à la date t
sur les données connues à t sont identiques à ceux calculés sur l'historique complet tronqué à t. Toute dépendance à une
donnée future ferait diverger les deux calculs."""
from __future__ import annotations

import numpy as np
import pytest

from backend.core.config import load_strategy_params
from backend.models.regime import classify_regime
from backend.strategies.base import build_strategies
from backend.strategies.cycle import Regles, simuler
from tests.test_maj_strategies import trend_df

DF = trend_df(900, drift=0.001, seed=7, start=0)
STRATS = build_strategies(load_strategy_params())


@pytest.mark.parametrize("s", STRATS, ids=lambda s: s.name)
def test_signaux_invariants_au_prefixe(s):
    full = s.signals(DF)
    for k in range(300, 900, 37):
        part = s.signals(DF.iloc[:k])
        assert np.array_equal(full.entry[:k], part.entry), (s.name, k)
        assert np.array_equal(full.exit[:k], part.exit), (s.name, k)


def test_regime_invariant_au_prefixe():
    reg = list(classify_regime(DF))
    for k in range(300, 900, 53):
        assert list(classify_regime(DF.iloc[:k])) == reg[:k]


@pytest.mark.parametrize("s", STRATS, ids=lambda s: s.name)
def test_estimation_du_cycle_sans_donnee_future(s):
    sig = s.signals(DF)
    for k in (500, 700):
        avant = simuler(DF.iloc[:k], s.signals(DF.iloc[:k]), Regles(), fin=k - 1)
        tout = [c for c in simuler(DF, sig, Regles(), fin=k - 1) if c["sortie"] < k]
        assert [c["net"] for c in avant] == pytest.approx([c["net"] for c in tout], abs=1e-12)

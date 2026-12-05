import numpy as np
import pandas as pd
import pytest

from backend.research.portefeuille import Parametres, simuler_portefeuille
from backend.strategies.base import Signals
from backend.strategies.cycle import Regles

H = 3_600_000
T0 = 1_700_000_000_000


def sim(*, missing, before, after=100., curr_close=100., with_clock=True):
    n = 40
    t = T0 + np.arange(n) * H
    data, sigs = {}, {}
    for market, signal in [("A", 19), ("B", 20)]:
        o, c = np.full(n, 100.), np.full(n, 100.)
        if market == "A":
            c[20], c[21], o[22], c[22] = before, curr_close, after, after
        df = pd.DataFrame({"open": o, "close": c, "high": np.maximum(o, c) + 1,
                           "low": np.minimum(o, c) - 1, "volume": 1.}, index=t)
        if market == "A" and missing:
            df = df.drop(t[21])
        data[market] = df
        sigs[market] = Signals(df.index == t[signal], np.zeros(len(df), bool), np.ones(len(df)), 8)
    r = simuler_portefeuille(data, sigs, Regles(frais=0, demi_ecart=0, glissement=0, stop_atr=100),
                             Parametres(), pas_ms=H if with_clock else None)
    return next(x.cost_eur for x in r["trades"] if x.market == "B")


@pytest.mark.parametrize("prev,expected", [(80., 23.75), (120., 26.25)])
def test_bougie_absente_derniere_cloture_connue(prev, expected):
    for future in (75., 125.):
        assert sim(missing=True, before=prev, after=future) == pytest.approx(expected)


@pytest.mark.parametrize("curr_close", [75., 125.])
def test_si_disponible_ouverture_du_moment_prioritaire(curr_close):
    assert sim(missing=False, before=120., curr_close=curr_close) == pytest.approx(25.)


def test_comportement_sans_horloge_preserve():
    assert sim(missing=True, before=80., with_clock=False) == pytest.approx(25.)

"""PATCH 15 (contre-expertise) — le moteur et le laboratoire appliquent la MÊME politique financière.

Scénarios identiques : l'espérance estimée par le moteur avant l'achat est celle des cycles du laboratoire ; en rejouant
bougie par bougie, les sorties décidées par le moteur (stop, invalidation, durée maximale) tombent exactement sur les
sorties simulées par le laboratoire ; la réallocation et les filtres utilisent la même estimation."""
from __future__ import annotations

from decimal import Decimal as D

import numpy as np
import pandas as pd

from backend.core.config import HardLimits
from backend.market_data.models import MarketInfo
from backend.market_data.universe import MarketState
from backend.portfolio.decision import DecisionEngine, HeldPosition, nets_cycle
from backend.strategies.base import Signals, Strategy
from backend.strategies.cycle import Regles, simuler
from tests.conftest import BTC_RAW

H = 3_600_000


def marche(n=1500, seed=3, drift=0.0004):
    rng = np.random.default_rng(seed)
    c = 100 * np.exp(np.cumsum(drift + rng.normal(0, 0.006, n)))
    o = np.concatenate([[c[0]], c[:-1]])
    idx = pd.Index([1_700_000_000_000 + i * H for i in range(n)], dtype="int64")
    return pd.DataFrame({"open": o, "high": np.maximum(o, c) * 1.003, "low": np.minimum(o, c) * 0.997, "close": c,
                         "volume": 1000.0}, index=idx)


class Regle(Strategy):
    """Règle de test contrôlée : entrée tous les 17 bougies, sortie (invalidation) toutes les 11 bougies."""
    name = "regle_test"

    def __init__(self) -> None:
        super().__init__({})

    def signals(self, df: pd.DataFrame) -> Signals:
        n = len(df)
        e = (np.arange(n) % 17 == 0)
        e[-1] = True
        x = (np.arange(n) % 11 == 0)
        return Signals(e, x, np.full(n, 0.8), 20)


def etat(px: float) -> MarketState:
    p = D(str(round(px, 4)))
    return MarketState(MarketInfo.from_bitvavo(BTC_RAW), best_bid=p, best_ask=p * D("1.0002"), last_price=p)


def test_esperance_du_moteur_egale_celle_du_laboratoire():
    df = marche()
    de = DecisionEngine([Regle()], HardLimits.load(), D("0.0025"), D("0.0015"))
    st = etat(float(df["close"].iloc[-1]))
    p = de.evaluate_entry(st.info, st, df, D(100), D(100), D(0), None, D(1_000_000))[0]
    spread = float((st.best_ask - st.best_bid) / ((st.best_ask + st.best_bid) / 2))
    labo = [x["net"] for x in simuler(df, Regle().signals(df), Regles(demi_ecart=spread / 2), fin=len(df) - 1)]
    assert p.details["methode"].startswith("cycle complet")
    assert p.details["n_signaux_independants"] == len(labo)
    assert abs(p.details["esperance_nette"] - float(np.mean(labo))) < 2e-4


def test_sorties_du_moteur_identiques_aux_sorties_du_laboratoire():
    df = marche(900, seed=8)
    strat = Regle()
    r = Regles()
    sig = strat.signals(df)
    de = DecisionEngine([strat], HardLimits.load(), D("0.0025"), D("0.0015"))
    cycles = simuler(df, sig, r, fin=len(df) - 1)
    assert len(cycles) >= 10
    lo = df["low"].to_numpy(float)
    for cy in cycles:
        e, i = cy["entree"], cy["signal"]
        a = float(__import__("backend.features.indicators", fromlist=["atr"]).atr(
            df["high"].to_numpy(float), df["low"].to_numpy(float), df["close"].to_numpy(float))[i])
        stop = D(str(float(df["close"].iloc[i]) - r.stop_atr * a))
        decision_bar = None
        for j in range(e, len(df) - 1):
            pos = HeldPosition(df.index.name or "BTC-EUR", D("1"), D("1"), int(df.index[e]), strat.name, stop,
                               bars_held=j - e + 1)
            # le pire prix de la bougie atteint par le moteur pendant la bougie j (stop) ...
            p = de.evaluate_exit(etat(lo[j]).info, etat(lo[j]), df.iloc[:j + 1], pos)
            if p.action == "vendre" and "stop" in p.reasons[0]:
                decision_bar = (j, "stop")
                break
            # ... puis la décision à la CLÔTURE de j (invalidation, durée maximale) exécutée à l'ouverture j + 1
            p = de.evaluate_exit(etat(float(df["close"].iloc[j])).info, etat(float(df["close"].iloc[j])),
                                 df.iloc[:j + 1], pos)
            if p.action == "vendre":
                decision_bar = (j + 1, "invalidation" if "invalidation" in p.reasons[0] else "durée maximale")
                break
        assert decision_bar == (cy["sortie"], cy["raison"]), (cy, decision_bar)


def test_reallocation_et_filtres_utilisent_l_estimation_du_cycle():
    df = marche()
    sig = Regle().signals(df)
    a = nets_cycle(df, sig, Regles())
    b = [x["net"] for x in simuler(df, sig, Regles(), fin=len(df) - 1)]
    assert np.allclose(a, b)
    import inspect

    import backend.analyse.filtres as F
    import backend.analyse.piliers as PI
    import backend.portfolio.decision as DE
    import backend.runner as RU
    for mod in (F, PI, DE, RU):
        src = inspect.getsource(mod)
        assert "forward_outcomes(" not in src and "expected_edge(" not in src, mod.__name__

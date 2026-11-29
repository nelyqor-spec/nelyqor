"""PATCH 5 : stratégies candidates multi-unités de temps — causalité (aucune donnée future), agrégation de bougies
complètes seulement, contexte supérieur disponible seulement après sa clôture, sélection par régime, et absence
d'intégration au moteur actif sans validation."""
from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from backend.strategies.court_terme import (
    REGIMES_AUTORISES,
    SelonRegime,
    bougies_superieures,
    candidates,
    contexte,
)

ROOT = Path(__file__).resolve().parents[1]
M5 = 300_000


def synth(n: int = 6000, seed: int = 3) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    r = rng.normal(0, 0.004, n) + np.where(np.arange(n) % 900 < 120, -0.002, 0.0003)
    c = 100 * np.exp(np.cumsum(r))
    o = np.r_[c[0], c[:-1]]
    idx = pd.Index([1_790_000_000_000 // M5 * M5 + i * M5 for i in range(n)], dtype="int64")
    return pd.DataFrame({"open": o, "high": np.maximum(o, c) * 1.002, "low": np.minimum(o, c) * 0.998, "close": c,
                         "volume": rng.lognormal(3, 1, n)}, index=idx)


def test_agregation_bougies_completes_seulement():
    df = synth(100)
    h1 = bougies_superieures(df, 60)
    assert all(int(t) % 3_600_000 == 0 for t in h1.index)
    g = df.index.to_numpy() // 3_600_000 * 3_600_000
    for t, row in h1.iterrows():
        part = df[g == t]
        assert len(part) == 12 and row["high"] == part["high"].max() and row["close"] == part["close"].iloc[-1]


def test_contexte_superieur_disponible_seulement_apres_sa_cloture():
    df = synth(200)
    ctx = contexte(df, 60, {"c": lambda s: s["close"].to_numpy()})["c"]
    h1 = bougies_superieures(df, 60)
    for i in (11, 12, 23, 24, 150):
        close_i = int(df.index[i]) + M5
        dispo = h1[h1.index + 3_600_000 <= close_i]
        attendu = float(dispo["close"].iloc[-1]) if len(dispo) else np.nan
        assert (np.isnan(ctx[i]) and np.isnan(attendu)) or ctx[i] == attendu, i


@pytest.mark.parametrize("strat", [*candidates(), *(SelonRegime(s) for s in candidates())], ids=lambda s: s.name)
def test_strategies_candidates_causales(strat):
    """Le signal à la bougie t est identique, que l'on connaisse ou non les bougies suivantes."""
    df = bougies_superieures(synth(9000), 15)
    full = strat.signals(df)
    for k in (900, 1700, len(df) - 7):
        part = strat.signals(df.iloc[:k])
        assert np.array_equal(full.entry[:k], part.entry), (strat.name, k)
        assert np.array_equal(full.exit[:k], part.exit), (strat.name, k)


def test_selection_par_regime_ne_fait_que_retirer_des_entrees():
    df = bougies_superieures(synth(9000), 15)
    for s in candidates():
        a, b = s.signals(df), SelonRegime(s).signals(df)
        assert not (b.entry & ~a.entry).any()
        assert -1.0 not in REGIMES_AUTORISES[s.name] or s.name == "cassure_volume"


def test_forte_baisse_seule_n_est_pas_un_signal():
    from backend.strategies.court_terme import RebondConfirme
    n = 600
    c = 100 * np.exp(np.cumsum(np.full(n, -0.004)))  # chute continue, aucun retournement
    idx = pd.Index([1_790_000_000_000 // 900_000 * 900_000 + i * 900_000 for i in range(n)], dtype="int64")
    df = pd.DataFrame({"open": np.r_[c[0], c[:-1]], "high": np.r_[c[0], c[:-1]] * 1.001, "low": c * 0.999, "close": c,
                       "volume": np.full(n, 10.0)}, index=idx)
    assert not RebondConfirme().signals(df).entry.any()


def test_candidates_absentes_du_moteur_actif_sans_validation():
    from backend.core.config import load_strategy_params
    from backend.strategies.base import build_strategies
    noms = {s.name for s in build_strategies(load_strategy_params())}
    assert not noms & {s.name for s in candidates()}
    assert "court_terme" not in (ROOT / "backend/runner.py").read_text()

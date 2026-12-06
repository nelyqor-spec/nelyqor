import numpy as np
import pandas as pd
import pytest

from backend.strategies.horizons import court_volume_soutenu


def barres(queue: float) -> pd.DataFrame:
    return pd.DataFrame({"open": [10., 10., 10.], "high": [11., 11., 11.],
                         "low": [8., 8., 9.], "close": [9., 9., 10.],
                         "volume": [20., 25., queue]})


@pytest.mark.parametrize("volume_futur", [1., 20., 100.])
def test_sortie_a_la_premiere_bougie_n_utilise_pas_la_fin(volume_futur):
    df = barres(volume_futur)
    assert not court_volume_soutenu(df).exit[0]
    assert not court_volume_soutenu(df.iloc[:1]).exit[0]


def test_volume_strictement_precedent_pour_les_sorties_suivantes():
    df = barres(100.)
    assert court_volume_soutenu(df).exit[1]
    df.loc[1, "volume"] = 20.
    assert not court_volume_soutenu(df).exit[1]


def test_entrees_sorties_et_forces_invariantes_sur_prefixes():
    n = 140
    rng = np.random.default_rng(42)
    v = rng.integers(10, 90, n)
    c = 100. + np.cumsum(rng.normal(0., 1., n))
    df = pd.DataFrame({"open": c + 0.1, "close": c, "high": c + 0.2,
                       "low": c - 0.2, "volume": v})
    complet = court_volume_soutenu(df)
    for k in (1, 2, 20, 96, 123, 139):
        coupe = court_volume_soutenu(df.iloc[:k])
        for nom in ("entry", "exit", "strength"):
            np.testing.assert_array_equal(getattr(coupe, nom), getattr(complet, nom)[:k])

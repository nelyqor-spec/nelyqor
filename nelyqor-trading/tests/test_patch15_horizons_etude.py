"""PATCH 15 — horizons (court / moyen / long) et protocole du laboratoire comparatif."""
from __future__ import annotations

import numpy as np
import pandas as pd

from backend.research import etude15 as E
from backend.research.synthetic import synthetic_universe
from backend.strategies.base import Signals
from backend.strategies.cycle import Regles
from backend.strategies.horizons import HORIZONS, STRATEGIES_AUTORISEES


def _data(n=3000, interval_ms=3_600_000):
    d = synthetic_universe(["AAA-EUR", "BBB-EUR"], n, seed=3)
    for df in d.values():
        df.index = (df.index[0] + (df.index - df.index[0]) * (interval_ms / 3_600_000)).astype("int64")
    return d


def test_trois_horizons_distincts_aucune_strategie_activee():
    assert set(HORIZONS) == {"court", "moyen", "long"}
    assert [h.unite for h in HORIZONS.values()] == ["15m", "1h", "1d"]
    noms = [s for h in HORIZONS.values() for s in h.strategies]
    assert len(noms) == len(set(noms)) == 9
    assert all(h.min_cycles == 20 for h in HORIZONS.values())      # exigence identique, jamais abaissée
    assert STRATEGIES_AUTORISEES == frozenset()                     # observation : aucune activation sans le propriétaire


def test_strategies_causales_et_sans_signal_sur_donnee_absente():
    df = next(iter(_data(2500).values()))
    trou = df.copy()
    trou.iloc[1000:1100] = np.nan
    for h in HORIZONS.values():
        for nom, f in h.strategies.items():
            s = f(df)
            assert len(s.entry) == len(df) and s.entry.dtype == bool, nom
            # causalité : tronquer le futur ne change aucun signal passé
            s2 = f(df.iloc[:1800])
            assert (s.entry[:1800] == s2.entry).all(), nom
            assert not f(trou).entry[1000:1100].any(), nom


def test_etude_segments_chronologiques_et_selection_corrigee():
    data = _data(3000)
    jamais = {"jamais": lambda d: Signals(np.zeros(len(d), bool), np.zeros(len(d), bool), np.zeros(len(d)), 10)}
    toujours = {"souvent": lambda d: Signals((np.arange(len(d)) % 37 == 0), np.zeros(len(d), bool), np.ones(len(d)), 10)}
    res = E.evaluer(data, {**jamais, **toujours}, Regles())
    assert all(not v for v in res["jamais"].values())
    pos = res["souvent"]
    assert pos["construction"] and pos["validation"] and pos["finale"]
    for mk, df in data.items():
        n = len(df)
        ts = df.index.to_numpy()
        for p in pos["construction"]:
            if p["marche"] == mk:
                assert p["ts_sortie"] < ts[n // 2]                      # aucun chevauchement avec la validation
        for p in pos["finale"]:
            if p["marche"] == mk:
                assert p["ts_entree"] >= ts[int(n * 0.75)]
    sel = E.selection(res, m=20)
    assert sel["seuil_construction"] > 2.5                              # Bonferroni pour 20 stratégies
    assert sel["strategies"]["jamais"]["validation"] is False
    m = E.metriques(pos["finale"], Regles(), 1000, 2)
    for k in ("n", "resultat_net_cumule", "esperance", "taux_reussite", "gain_moyen", "perte_moyenne", "drawdown_max",
              "couts_totaux", "exposition", "incertitude", "par_regime"):
        assert k in m
    assert E.metriques([], Regles(), 10, 1)["n"] == 0


def test_verdict_exige_validation_periode_finale_et_robustesse():
    ok = {"n": 40, "esperance": 0.004, "incertitude": {"p_negative": 0.02, "blocs": E.MIN_BLOCS_VERDICT}}
    assert E.verdict(ok, {"esperance": 0.001}, False).startswith("non retenue")
    assert E.verdict(ok, {"esperance": 0.001}, True).startswith("avantage ROBUSTE")
    assert "NON établi" in E.verdict({**ok, "incertitude": {"p_negative": 0.2, "blocs": E.MIN_BLOCS_VERDICT}}, {"esperance": 0.001}, True)
    assert "dégradée" in E.verdict(ok, {"esperance": -0.001}, True)
    assert "trop peu" in E.verdict({**ok, "n": 5}, {"esperance": 0.001}, True)


def test_bootstrap_par_blocs_mensuels():
    rng = np.random.default_rng(1)
    pos = [{"net": float(rng.normal(0.001, 0.02)), "ts_entree": i * 86_400_000} for i in range(120)]
    b = E.bootstrap_mensuel(pos)
    assert b["blocs"] == 4 and b["ic90"][0] < b["ic90"][1]
    assert E.bootstrap_mensuel(pos[:1])["p_negative"] is None


def test_references_passif_et_euros():
    data = _data(1000)
    r = E.references(data, Regles())
    assert set(r) == {"construction", "validation", "finale"}
    assert all(x["euros_conserves"] == 0.0 and x["marches"] == 2 for x in r.values())


def test_regime_causal():
    df = pd.DataFrame({"close": np.linspace(1, 3, 400)})
    g = E.regime(df)
    assert g[100] == "inconnu" and g[399] == "haussier"

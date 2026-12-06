"""PATCH 15 — évaluation sur cycle complet (entrée → gestion → sortie → résultat net)."""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from backend.strategies.base import Signals
from backend.strategies.cycle import Regles, estimer, horizon, seuil_tests_multiples, simuler

H = 3_600_000


def _df(close, open_=None, low=None, high=None):
    c = np.asarray(close, dtype=float)
    o = c.copy() if open_ is None else np.asarray(open_, dtype=float)
    lo = np.minimum(o, c) * 0.999 if low is None else np.asarray(low, dtype=float)
    hi = np.maximum(o, c) * 1.001 if high is None else np.asarray(high, dtype=float)
    return pd.DataFrame({"ts": np.arange(len(c)) * H, "open": o, "high": hi, "low": lo, "close": c, "volume": 1.0})


def _sig(entry, exit_=None, max_bars=5):
    e = np.asarray(entry, dtype=bool)
    x = np.zeros_like(e) if exit_ is None else np.asarray(exit_, dtype=bool)
    return Signals(e, x, np.ones(len(e)), max_bars)


SANS_COUT = Regles(frais=0.0, demi_ecart=0.0, glissement=0.0)


def test_achat_a_l_ouverture_suivante_et_sortie_par_duree_maximale():
    c = np.linspace(100, 120, 30)
    o = c - 0.5
    entry = np.zeros(30, bool)
    entry[5] = True
    p = simuler(_df(c, o), _sig(entry, max_bars=4), SANS_COUT, atr_v=np.full(30, 1.0))
    assert len(p) == 1
    assert p[0]["entree"] == 6 and p[0]["raison"] == "durée maximale"
    # sortie à l'ouverture qui suit la 4e bougie détenue
    assert p[0]["sortie"] == 6 + 4
    assert p[0]["net"] == pytest.approx(o[10] / o[6] - 1)


def test_stop_traverse_par_un_gap_sort_a_l_ouverture_et_non_au_stop():
    c = np.full(20, 100.0)
    o = c.copy()
    lo = c * 0.999
    o[8], c[8], lo[8] = 90.0, 90.0, 89.0          # gap baissier sous le stop (100 - 2,5 × 1 = 97,5)
    entry = np.zeros(20, bool)
    entry[5] = True
    p = simuler(_df(c, o, lo), _sig(entry, max_bars=10), SANS_COUT, atr_v=np.full(20, 1.0))
    assert p[0]["raison"] == "stop"
    assert p[0]["net"] == pytest.approx(90.0 / 100.0 - 1)     # pire que le stop théorique


def test_stop_et_signal_de_sortie_dans_la_meme_bougie_le_stop_est_retenu():
    c = np.full(20, 100.0)
    lo = c * 0.999
    lo[9] = 97.0
    entry = np.zeros(20, bool)
    entry[5] = True
    ex = np.zeros(20, bool)
    ex[9] = True
    p = simuler(_df(c, low=lo), _sig(entry, ex, max_bars=10), SANS_COUT, atr_v=np.full(20, 1.0))
    assert p[0]["raison"] == "stop"


def test_renouvellement_un_signal_persistant_ne_rachete_pas():
    c = np.full(60, 100.0)
    entry = np.ones(60, bool)
    a = np.full(60, 1.0)
    avec = simuler(_df(c), _sig(entry, max_bars=3), SANS_COUT, atr_v=a)
    sans = simuler(_df(c), _sig(entry, max_bars=3), Regles(0, 0, 0, renouvellement=False), atr_v=a)
    assert len(avec) == 1
    assert len(sans) > 10
    # un nouveau signal (après être redevenu faux) est pris immédiatement : aucun délai arbitraire
    entry2 = np.zeros(60, bool)
    entry2[[5, 10]] = True
    p = simuler(_df(c), _sig(entry2, max_bars=3), SANS_COUT, atr_v=a)
    assert [x["signal"] for x in p] == [5, 10]


def test_position_encore_ouverte_en_fin_de_donnees_non_comptee():
    c = np.full(10, 100.0)
    entry = np.zeros(10, bool)
    entry[7] = True
    assert simuler(_df(c), _sig(entry, max_bars=20), SANS_COUT, atr_v=np.full(10, 1.0)) == []


def test_couts_et_conditions_degradees_reduisent_le_resultat():
    c = np.linspace(100, 110, 40)
    entry = np.zeros(40, bool)
    entry[[3, 15]] = True
    a = np.full(40, 1.0)
    df, s = _df(c), _sig(entry, max_bars=5)
    brut = [x["net"] for x in simuler(df, s, SANS_COUT, atr_v=a)]
    r = Regles()
    net = [x["net"] for x in simuler(df, s, r, atr_v=a)]
    deg = [x["net"] for x in simuler(df, s, r.degradees(), atr_v=a)]
    assert all(n < b for n, b in zip(net, brut, strict=True))
    assert sum(deg) < sum(net)
    # frais aller-retour ≈ 0,5 % + écart et glissement ≈ 0,3 %
    assert brut[0] - net[0] == pytest.approx(0.008, abs=0.002)


def test_signal_sans_atr_valide_ignore():
    c = np.full(20, 100.0)
    entry = np.zeros(20, bool)
    entry[5] = True
    a = np.full(20, np.nan)
    assert simuler(_df(c), _sig(entry), SANS_COUT, atr_v=a) == []


def test_estimer_et_seuil_corrige():
    e = estimer([0.01, -0.005, 0.02, 0.0, 0.004])
    assert e["n"] == 5 and e["t"] is not None and e["borne_basse"] < e["moyenne"]
    assert estimer([])["moyenne"] is None
    assert seuil_tests_multiples(1) == pytest.approx(1.2816, abs=1e-3)
    assert seuil_tests_multiples(240) > 3.0 > seuil_tests_multiples(10)


def test_horizon_deduit_de_la_duree_reelle():
    assert horizon(None, H) is None
    assert horizon(3, H) == "court terme"
    assert horizon(24, H) == "moyen terme"
    assert horizon(30, 4 * H) == "long terme"

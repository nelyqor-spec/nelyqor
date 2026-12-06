"""PATCH 15 (contre-expertise) — outils statistiques et familles de recherche : causalité, unités, tests répétés."""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from backend.research import recherche as R

J = 86_400_000


def jours(n=900, seed=1, drift=0.0005, t0=1_600_000_000_000 // J * J):
    rng = np.random.default_rng(seed)
    c = 100 * np.exp(np.cumsum(drift + rng.normal(0, 0.03, n)))
    o = np.concatenate([[c[0]], c[:-1]])
    return pd.DataFrame({"open": o, "high": np.maximum(o, c) * 1.01, "low": np.minimum(o, c) * 0.99, "close": c,
                         "volume": rng.uniform(1e3, 2e3, n)}, index=pd.Index(t0 + J * np.arange(n), dtype="int64"))


def test_verification_unites_et_trous():
    df = jours(100)
    v = R.verifier(df, J)
    assert v["ok"] and v["unite_ms"] and v["trous"] == 0
    secondes = df.set_axis(pd.Index(df.index // 1000))
    assert R.verifier(secondes, J)["unite_ms"] is False                    # horodatage en secondes : détecté
    trou = df.drop(df.index[40:45])
    assert R.verifier(trou, J)["bougies_manquantes"] == 5                  # compté, jamais comblé


def test_bootstrap_stationnaire_et_sharpe_degonfle():
    rng = np.random.default_rng(2)
    bruit = rng.normal(0, 0.02, 1000)
    b = R.bootstrap_stationnaire(bruit, tirages=500)
    assert abs(b.mean() - bruit.mean()) < 0.002 and 0.2 < (b <= 0).mean() < 0.95
    seul = R.sharpe_deflate(bruit + 0.002, n_essais=1)
    beaucoup = R.sharpe_deflate(bruit + 0.002, n_essais=200)
    assert beaucoup["dsr"] < seul["dsr"]                                    # plus d'essais : exigence plus forte
    assert R.sharpe_deflate(bruit[:10], 5)["dsr"] is None


def test_reality_check_hasard_et_avantage_reel():
    rng = np.random.default_rng(3)
    hasard = {f"s{k}": rng.normal(0, 0.02, 800) for k in range(30)}
    assert R.reality_check(hasard, tirages=300)["p_valeur"] > 0.10         # le meilleur de 30 hasards : pas significatif
    vrai = {**hasard, "bon": rng.normal(0.006, 0.02, 800)}
    assert R.reality_check(vrai, tirages=300)["p_valeur"] < 0.05


def test_regimes_causaux_et_categories():
    df = jours(800, seed=4)
    g = R.regimes(df)
    assert set(g) <= set(R.REGIMES)
    g2 = R.regimes(df.iloc[:500])
    assert (g[:500] == g2).all()                                            # aucune information future


def test_profil_crypto():
    btc = jours(800, seed=5)
    p = R.profil(jours(800, seed=6), btc)
    for k in ("volatilite_annuelle", "duree_moyenne_tendance_j", "frequence_fausse_cassure", "beta_btc",
              "correlation_btc", "volume_median_eur_30j"):
        assert k in p


def test_conditionnement_btc_sans_information_du_jour():
    btc = jours(400, seed=7)
    df = jours(400, seed=8)
    f = R.conditionnel_btc(lambda d: R.tsmom(5, 5)(d), btc, sma_j=20)
    s = f(df)
    # modifier le BTC du DERNIER jour ne change pas la décision de ce jour (on lit la veille)
    btc2 = btc.copy()
    btc2.iloc[-1, btc2.columns.get_loc("close")] *= 10
    assert (R.conditionnel_btc(lambda d: R.tsmom(5, 5)(d), btc2, sma_j=20)(df).entry == s.entry).all()


def test_rotation_comptabilite_et_minimum():
    d = {m: jours(300, seed=k) for k, m in enumerate(("A-EUR", "B-EUR", "C-EUR", "D-EUR"))}
    r = R.rotation(d, None, filtre_btc=False, capital=100, min_volume_eur=0)
    assert r["valeur"].iloc[0] == pytest.approx(100) and r["frais_eur"] > 0 and r["echanges"] > 0
    petit = R.rotation(d, None, filtre_btc=False, capital=10, min_volume_eur=0)
    assert petit["echanges"] == 0 and petit["valeur_finale"] == pytest.approx(10)   # 3,33 € < minimum de 5 €


def test_apprentissage_sans_donnees_futures():
    df = jours(1200, seed=9)
    s1, meta = R.signaux_ml(df, None, "logistique", plis=3, min_apprentissage=400)
    choc = df.copy()
    choc.iloc[1000:, :4] *= 3                                               # avenir modifié
    s2, _ = R.signaux_ml(choc, None, "logistique", plis=3, min_apprentissage=400)
    # le pli [400, 666) n'est appris que sur des cibles connues avant lui : identique
    assert (s1.strength[:666] == s2.strength[:666]).all()
    assert meta["plis"] >= 2 and meta["brier_reference"] > 0

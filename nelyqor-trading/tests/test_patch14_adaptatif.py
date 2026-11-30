"""PATCH 14 final : trading adaptatif (coûts, régimes, apprentissage sans anticipation, portefeuilles virtuels)."""
from __future__ import annotations

from collections import deque

import numpy as np

from backend.analyse.haute_frequence import Bougie
from backend.strategies.adaptatif_direct import ObservateurAdaptatif, score_selection
from backend.strategies.adaptative import (
    FRAIS_TAKER,
    MINIMUM_EUR,
    Apprentissage,
    PortefeuilleVirtuel,
    caracteristiques,
    configurations,
    couts,
    regime,
    trajectoire,
)


def _serie(n=2000, derive=0.0, seed=2):
    rng = np.random.default_rng(seed)
    c = 100 * np.exp(np.cumsum(rng.normal(derive, 0.001, n)))
    o = np.concatenate(([c[0]], c[:-1]))
    return o, np.maximum(o, c) * 1.0004, np.minimum(o, c) * 0.9996, c, rng.uniform(50, 150, n)


def test_couts_spread_compte_une_fois_et_glissement_selon_la_taille():
    a = couts(0.001, 50, 100_000)
    assert abs(a["total"] - (2 * FRAIS_TAKER + 0.001 + a["glissement"])) < 1e-12
    assert couts(0.001, 5_000, 1_000)["glissement"] > a["glissement"]


def test_caracteristiques_sans_anticipation():
    o, h, lo, c, v = _serie()
    f = caracteristiques(o, h, lo, c, v)
    i = 1500
    c2 = c.copy()
    c2[i + 1:] *= 2
    f2 = caracteristiques(o, h, lo, c2, v)
    for k in f:
        assert np.allclose(f[k][:i + 1], f2[k][:i + 1], equal_nan=True), k


def test_regimes_et_aucun_achat_en_marche_peu_liquide_ou_volatil():
    o, h, lo, c, v = _serie(derive=0.0004)
    f = caracteristiques(o, h, lo, c, v)
    assert regime(f, 1900, c[1900]) in ("haussier", "lateral", "retournement")
    f["vol_min_eur"] = f["vol_min_eur"].copy()
    f["vol_min_eur"][1900] = 10.0
    assert regime(f, 1900, c[1900]) == "peu_liquide"
    assert configurations(f, 1900, o[1900], h[1900], lo[1900], c[1900], "peu_liquide") == []


def test_apprentissage_reste_en_euros_sans_esperance_positive():
    a = Apprentissage()
    for _ in range(40):
        a.ajouter("x", -0.002)
    assert not a.esperance("x")["autorise"]
    assert not a.esperance("inconnu")["autorise"] and "insuffisant" in a.esperance("inconnu")["raison"]
    for _ in range(40):
        a.ajouter("y", 0.004)
    assert a.esperance("y")["autorise"]


def test_trajectoire_entre_apres_le_signal_et_inclut_les_couts():
    o, h, lo, c, v = _serie()
    f = caracteristiques(o, h, lo, c, v)
    t = trajectoire(o, h, lo, c, f, 1000, 0.003)
    assert t is not None and t["entree_idx"] == 1001 and t["entree"] == o[1001]
    brut = t["sortie"] / t["entree"] - 1
    assert t["net"] < brut


def test_portefeuille_minimum_doublons_et_ventes_uniques():
    pf = PortefeuilleVirtuel(100.0)
    assert not pf.acheter("A-EUR", 10.0, MINIMUM_EUR - 0.01, FRAIS_TAKER, 0, {})
    assert pf.acheter("A-EUR", 10.0, 20.0, FRAIS_TAKER, 0, {})
    assert not pf.acheter("A-EUR", 10.0, 20.0, FRAIS_TAKER, 1, {})       # aucun achat dupliqué
    assert pf.vendre("A-EUR", 11.0, FRAIS_TAKER, 2, "test") is not None
    assert pf.vendre("A-EUR", 11.0, FRAIS_TAKER, 3, "test") is None      # aucune vente dupliquée
    assert pf.montant({}, 0.0001) <= pf.especes and pf.especes <= 100.0 * 1.2


def test_score_selection_signale_les_donnees_manquantes():
    assert score_selection(5e6, None, 0.001, 1000) is None
    assert score_selection(5e6, 0.0005, 0.001, 100) is None
    assert score_selection(5e7, 0.0003, 0.002, 1000) > score_selection(5e6, 0.002, 0.002, 1000)


class _Etat:
    def __init__(self, n):
        o, h, lo, c, v = _serie(n)
        self.minutes = deque(Bougie(1_000 * 60_000 + k * 60_000, o[k], h[k], lo[k], c[k], v[k]) for k in range(n))


def test_observateur_donnees_insuffisantes_puis_observation_sans_ordre():
    j: list = []
    ob = ObservateurAdaptatif(j.append)
    court = _Etat(100)
    now = (1_000 + 100) * 60_000 + 1000
    ob.seconde(now, {"C-EUR": court}, {"C-EUR": {"bid": 1, "ask": 1.001, "spread_bps": 10, "ts": now}})
    assert "C-EUR" in ob.etat()["donnees_insuffisantes"]
    long = _Etat(1500)
    now = (1_000 + 1500) * 60_000 + 1000
    ob.seconde(now, {"L-EUR": long}, {"L-EUR": {"bid": 100, "ask": 100.05, "spread_bps": 5, "ts": now}})
    d = ob.etat()["marches"]["L-EUR"]
    assert d["statut"] == "analysé" and d["statut_decision"] == "expérimental (observation)"
    assert d["decision"] == "attendre"           # aucun historique appris : le robot reste en euros
    assert all(x["mode"] == "observation" for x in j)

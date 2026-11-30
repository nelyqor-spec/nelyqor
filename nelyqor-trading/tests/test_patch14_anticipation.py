"""Correction complémentaire du PATCH 14 : méthodes d'entrée anticipée (observation seulement)."""
from __future__ import annotations

import random
from collections import deque

import numpy as np

from backend.strategies.anticipation import (
    HISTO_S,
    METHODES,
    ObservateurAnticipation,
    PositionVirt,
    ajouter,
    caracteristiques,
    grille,
    signaux,
    simuler,
)

T0 = 1_700_000_000


def _trades(pompe: bool = True) -> list[tuple[int, float, float, str]]:
    """2 h calmes, puis accumulation d'acheteurs (10 min), accélération (+8 %), repli, reprise."""
    rnd = random.Random(3)
    out, px = [], 1.0
    for s in range(3 * 3600):
        phase = s - 7200
        if pompe and 0 <= phase < 600:
            drift, nb, buy = 0.00002, 4, 0.8
        elif pompe and 600 <= phase < 900:
            drift, nb, buy = 0.00025, 8, 0.85
        elif pompe and 900 <= phase < 1500:
            drift, nb, buy = -0.0001, 3, 0.35
        elif pompe and 1500 <= phase < 1900:
            drift, nb, buy = 0.00008, 5, 0.75
        else:
            drift, nb, buy = 0.0, 1 if s % 3 == 0 else 0, 0.5
        for k in range(nb):
            px *= 1 + drift + rnd.gauss(0, 0.0003)
            out.append(((T0 + s) * 1000 + k, px, 10.0, "buy" if rnd.random() < buy else "sell"))
    return out


def _g(tr):
    secs: deque = deque()
    for t in tr:
        ajouter(secs, *t)
    return grille(list(secs), T0, T0 + 3 * 3600 - 1), secs


def test_agregats_par_seconde_et_transactions_anciennes_ignorees():
    d: deque = deque()
    ajouter(d, 5000, 10.0, 1.0, "buy")
    ajouter(d, 5500, 12.0, 2.0, "sell")
    ajouter(d, 4000, 99.0, 1.0, "buy")     # plus ancienne : ignorée
    assert d[-1][1:] == [10.0, 12.0, 10.0, 12.0, 10.0, 24.0, 2.0]


def test_aucune_anticipation_les_caracteristiques_ne_dependent_pas_du_futur():
    g, _ = _g(_trades())
    f = caracteristiques(g)
    i = 7200 + 650
    g2 = {k: v.copy() for k, v in g.items()}
    for k in ("ouv", "haut", "bas", "px"):
        g2[k][i + 1:] *= 3.0
    g2["ach"][i + 1:] *= 50
    f2 = caracteristiques(g2)
    for k in f:
        assert np.allclose(f[k][:i + 1], f2[k][:i + 1], equal_nan=True), k
    s1, s2 = signaux(g, f), signaux(g2, f2)
    for m in METHODES:
        assert (s1[m][:i + 1] == s2[m][:i + 1]).all(), m


def test_les_trois_methodes_sont_independantes_et_rien_sans_mouvement():
    g, _ = _g(_trades(pompe=False))
    sg = signaux(g, caracteristiques(g))
    assert sum(int(sg[m].sum()) for m in METHODES) == 0
    g, _ = _g(_trades())
    sg = signaux(g, caracteristiques(g))
    assert set(sg) == set(METHODES)
    assert sg["acceleration"].any() or sg["anticipee"].any()


def test_simulation_execute_apres_la_decision_avec_frais_et_glissement():
    g, _ = _g(_trades())
    f = caracteristiques(g)
    sg = signaux(g, f)
    for m in METHODES:
        for o in simuler(g, f, sg[m], m, "X-EUR", T0):
            assert o["t"] // 1000 - T0 >= HISTO_S
            assert o["brut"] - o["net"] > 0.01          # frais 0,5 % + glissement 1 % aller-retour
            assert 0 < o["fraction"] <= 0.05


def test_stop_teste_avant_le_plus_haut_et_taille_selon_le_risque():
    p = PositionVirt.ouvrir("anticipee", "X-EUR", 100.0, 0.01, 0)
    assert abs(p.stop / p.e - (1 - 0.025)) < 1e-9
    assert p.fraction_capital(0.0) == 0.0               # confiance nulle : aucune taille
    assert p.fraction_capital(1.0) <= 0.05
    fin = p.seconde(1, 100.0, 200.0, p.stop - 1, 150.0)  # gap sous le stop dans la même seconde qu'un pic : stop d'abord
    assert fin is not None and fin[1] == "stop"


def test_observateur_journalise_sans_ordre():
    j: list = []
    ob = ObservateurAnticipation(j.append)
    for t in _trades():
        ob.transaction("X-EUR", *t)
        s = t[0] // 1000
        if s != ob.vu_s.get("_", 0):
            ob.vu_s["_"] = s
            if s % 5 == 0:
                ob.seconde((s + 1) * 1000, {"X-EUR"})
    assert all(x["mode"] == "observation" for x in j)
    assert not hasattr(ob, "ordres")
    e = ob.etat()
    assert set(METHODES) <= set(e) and "observation" in e["note"]

from itertools import permutations

import numpy as np
import pytest

from backend.research import etude15 as E
from backend.strategies.cycle import Regles


def ligne(bougie, net, marche):
    return {"ts_sortie": bougie, "ts_entree": 0, "net": net, "marche": marche,
            "barres": 2, "raison": "invalidation", "regime": "range"}


def m(positions, marches=3):
    return E.metriques(list(positions), Regles(), 100, marches)


def test_toutes_permutations_du_contre_exemple_horaire():
    pos = [ligne(100, 0.30, "A"), ligne(100, -0.30, "B"), ligne(100, -0.30, "C")]
    for p in permutations(pos):
        r = m(p)
        assert r["drawdown_max"] == pytest.approx(-0.1)
        assert r["resultat_net_cumule"] == pytest.approx(-0.1)
        assert r["bougies_sorties_multiples"] == 1
        assert r["drawdown_base"] == "resultats_realises_par_bougie"


def test_chronologie_entre_bougies_preservee():
    pos = [ligne(300, .10, "A"), ligne(100, .20, "A"), ligne(200, -.30, "A")]
    r = m(pos, 1)
    assert r["drawdown_max"] == pytest.approx(-.30)
    assert r["resultat_net_cumule"] == pytest.approx(0.)
    assert r["bougies_sorties_multiples"] == 0


def test_regrouper_engagements_et_neutralite_des_permutations():
    rng = np.random.default_rng(42)
    pos = [ligne(t, v, str(i)) for t, vals in enumerate(
           [[.012, .008], [-.02, .005], [-.04, .01, -.004], [.03]], start=1)
           for i, v in enumerate(vals)]
    ref = m(pos, 1)
    assert ref["drawdown_max"] == pytest.approx(-.049)
    assert ref["resultat_net_cumule"] == pytest.approx(.001)
    for _ in range(100):
        r = m([pos[i] for i in rng.permutation(len(pos))], 1)
        assert r["drawdown_max"] == ref["drawdown_max"]
        assert r["resultat_net_cumule"] == ref["resultat_net_cumule"]
        assert r["bougies_sorties_multiples"] == 3


def test_aucune_position_conserve_la_note_existante():
    assert m([]) == {"n": 0, "note": "aucune position terminée"}

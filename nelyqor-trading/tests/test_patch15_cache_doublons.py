"""L'ordre des lignes de la réponse ne doit pas trancher un conflit de bougies."""
import pandas as pd
import pytest

from backend.core.config import HardLimits
from backend.portfolio.observation import ObservateurHorizons

M = "ESSAI-EUR"
NOW = (1_798_730_800_000 // 86_400_000) * 86_400_000
Q = 900_000


def aplaties(pas):
    return [[NOW - i * pas, "100", "100.5", "99.5", "100", "100"] for i in range(400, 0, -1)]


def cassure(pas):
    return [NOW - pas, 100, 102.2, 99.5, 102, 400]


@pytest.mark.parametrize("ordre_inverse", [False, True])
def test_un_conflit_ne_devient_jamais_un_signal(ordre_inverse):
    obs = ObservateurHorizons(HardLimits.load())
    ref = aplaties(Q)
    obs.mettre_en_cache(M, "15m", ref, NOW - Q)
    assert "15m" in obs.donnees(M, None)  # cache préexistant
    conflictuelles = [*ref, cassure(Q)]
    obs.mettre_en_cache(M, "15m", conflictuelles[::-1] if ordre_inverse else conflictuelles, NOW)
    etat = {}
    r = obs.observer(etat, [M], {}, {M: 5.}, {M: 5e6}, NOW)
    assert r["execute"] and r["propositions"] == []
    assert r["resultats"][M]["etapes"][0]["statut"] == "echec"
    assert etat["observees"] == []
    assert "15m" not in obs.donnees(M, None)
    assert (M, "15m") in obs.a_rafraichir([M], NOW + 4*Q)


@pytest.mark.parametrize(("unite", "pas"), [("15m", Q), ("1d", 86_400_000)])
def test_doublon_contradict_mais_non_cloture_ne_pollue_pas(unite, pas):
    obs = ObservateurHorizons(None)
    ref = aplaties(pas)
    incompletes = [[NOW, 100, 200, 90, 200, 900], [NOW, 10, 11, 9, 10, 20]]
    obs.mettre_en_cache(M, unite, [*ref, *incompletes], NOW)
    assert len(obs.donnees(M, None)[unite]) == 400
    assert int(obs.donnees(M, None)[unite].index[-1]) == NOW - pas


@pytest.mark.parametrize(("unite", "pas"), [("15m", Q), ("1d", 86_400_000)])
def test_simple_permutation_et_doublon_identique_restent_acceptes(unite, pas):
    obs = ObservateurHorizons(None)
    ref = aplaties(pas)
    obs.mettre_en_cache(M, unite, ref, NOW)
    avant = obs.donnees(M, None)[unite].copy()
    doublon = [ref[-1][0], *[float(x) for x in ref[-1][1:]]]
    obs.mettre_en_cache(M, unite, [doublon, *ref[::-1]], NOW)
    pd.testing.assert_frame_equal(obs.donnees(M, None)[unite], avant)


def test_reprise_sur_reponse_suivante_coherente():
    obs = ObservateurHorizons(HardLimits.load())
    ref = aplaties(Q)
    obs.mettre_en_cache(M, "15m", [*ref, cassure(Q)], NOW)
    assert "15m" not in obs.donnees(M, None)
    obs.mettre_en_cache(M, "15m", [*ref[:-1], cassure(Q)], NOW)
    etat = {}
    r = obs.observer(etat, [M], {}, {M: 5.}, {M: 5e6}, NOW)
    assert r["resultats"][M]["etapes"][3]["statut"] == "ok"
    assert etat["observees"][0]["ts_signal"] == NOW - Q

from dataclasses import replace

import numpy as np
import pandas as pd
import pytest

from backend.research import etude15 as E
from backend.strategies.base import Signals
from backend.strategies.cycle import Regles

H = 3_600_000
T0 = 1_700_000_000_000


def heure(i):
    return T0 + i * H


def echantillon():
    return pd.DataFrame(dict(open=100., high=101., low=99.5, close=100., volume=100.),
                        index=heure(np.arange(640)))


def signal(d):
    return Signals(d.index.to_numpy() == heure(250), np.zeros(len(d), bool), np.ones(len(d)), 3)


def etudier(df, regles=Regles(), *, degrade=False):
    d = {}
    r = E.evaluer({"A": df}, {"fixe": signal}, regles, degrade=degrade, pas_ms=H, diagnostics=d)
    return r["fixe"]["construction"], d["fixe"]["construction"]


@pytest.mark.parametrize("stress, ouverture", [(False, 251), (True, 252)])
def test_ouverture_introuvable_non_remplacee_par_la_suivante(stress, ouverture):
    cycles, d = etudier(echantillon().drop(index=heure(ouverture)), degrade=stress)
    assert cycles == []
    assert d == {"entrees_indeterminees": 1, "cycles_avec_trou": 0}


def test_limite_ne_se_remplit_pas_apres_echeance():
    df = echantillon().drop(index=[heure(251), heure(252)])
    df.loc[heure(253), "low"] = 97.
    cycles, d = etudier(df, replace(Regles(), ordre="limite", ttl=2, decalage_limite=.015))
    assert cycles == []
    assert d["entrees_indeterminees"] == 1


def test_tenue_reste_calendaire_et_trou_signale():
    cycles, d = etudier(echantillon().drop(index=[heure(253), heure(254)]))
    assert len(cycles) == 1
    assert (cycles[0]["ts_entree"], cycles[0]["ts_sortie"]) == (heure(251), heure(255))
    assert cycles[0]["duree_ms"] == 4 * H
    assert cycles[0]["raison"] == "durée maximale"
    assert d == {"entrees_indeterminees": 0, "cycles_avec_trou": 1}


def test_grille_dense_meme_sortie_a_echeance():
    cycles, d = etudier(echantillon())
    assert len(cycles) == 1
    assert (cycles[0]["ts_entree"], cycles[0]["ts_sortie"]) == (heure(251), heure(254))
    assert d == {"entrees_indeterminees": 0, "cycles_avec_trou": 0}

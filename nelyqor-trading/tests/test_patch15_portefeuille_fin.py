"""Une fin d'étude est une borne d'information, pas juste de signaux."""
import numpy as np
import pandas as pd
import pytest

from backend.research.portefeuille import Parametres, simuler_portefeuille
from backend.strategies.base import Signals
from backend.strategies.cycle import Regles

T0, PAS = 1_700_000_000_000, 900_000


def scenario(dernier_signal=14, futur="hausse", ordre="marche", second=False):
    index = T0 + np.arange(30)*PAS
    d = pd.DataFrame(dict(open=100., high=101., low=99., close=100.), index=index)
    d.iloc[19] = [100, 111, 99, 110]
    if futur == "hausse":
        d.iloc[20:] = [140, 141, 139, 140]
    else:
        d.iloc[20:] = [20, 21, 19, 20]
    sig = Signals(np.arange(30)==dernier_signal, np.zeros(30,bool), np.ones(30), 100)
    r = Regles(frais=0, frais_maker=0, demi_ecart=0, glissement=0, stop_atr=40, ordre=ordre)
    data, sigs = {"A":d}, {"A":sig}
    if second:
        data["B"], sigs["B"] = d.iloc[20:], Signals(np.zeros(10,bool), np.zeros(10,bool), np.ones(10), 100)
    return data, sigs, r, index


@pytest.mark.parametrize("futur", ["hausse","chute"])
def test_fin_ne_voit_ni_cloture_ni_stop_futurs(futur):
    d,s,r,t = scenario(futur=futur,second=True)
    res = simuler_portefeuille(d,s,r,Parametres(),fin=int(t[20]),pas_ms=PAS)
    assert res["valeur_finale"] == pytest.approx(102.5)
    assert res["positions_ouvertes_fin"] == 1
    assert res["positions_cloturees"] == 0
    assert res["valeur"].index.tolist() == list(t[:20])
    assert res["valeur_liquidative"].iloc[-1] == pytest.approx(res["valeur_finale"])
    assert res["baisse_max"] == 0


@pytest.mark.parametrize("ordre", ["marche","limite"])
def test_signal_avant_fin_ne_peut_pas_remplir_apres(ordre):
    d,s,r,t = scenario(19,"chute",ordre)
    res = simuler_portefeuille(d,s,r,Parametres(),fin=int(t[20]))
    assert res["positions_cloturees"] == res["positions_ouvertes_fin"] == 0
    assert res["valeur_finale"] == 100
    assert res["valeur"].index[-1] == t[19]


def test_borne_fin_au_milieu_de_bougie_connue_n_expose_pas_sa_cloture():
    d,s,r,t = scenario()
    res = simuler_portefeuille(d,s,r,Parametres(),fin=int(t[19]+PAS//2),pas_ms=PAS)
    assert res["valeur"].index[-1] == t[18]
    assert res["valeur_finale"] == 100


def test_pas_de_donnees_eligibles_avant_la_fin():
    d,s,r,t = scenario()
    assert simuler_portefeuille(d,s,r,Parametres(),fin=int(t[0])) == {"disponible":False}


def test_recalcul_sans_partiel_respecte_fin_identique_aux_donnees_tronquees():
    d,s,r,t = scenario(futur="chute")
    from dataclasses import replace
    r = replace(r, sortie="partiel")
    p = Parametres(fraction_position=.06)
    attendue = simuler_portefeuille({"A":d["A"].iloc[:20]},s,r,p,pas_ms=PAS)
    calc = simuler_portefeuille(d,s,r,p,fin=int(t[20]),pas_ms=PAS)
    assert calc["partiels_non_protegeables"] == 1
    assert calc["positions_cloturees"] == 0
    assert calc["positions_ouvertes_fin"] == 1
    pd.testing.assert_series_equal(calc["valeur_liquidative"],attendue["valeur_liquidative"])
    assert calc["valeur_finale"] == pytest.approx(attendue["valeur_finale"])

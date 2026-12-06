"""Minimum nominal du stop initial, séparé du minimum d'achat."""
import numpy as np
import pandas as pd
import pytest

from backend.research.portefeuille import Parametres, simuler_portefeuille
from backend.strategies.base import Signals
from backend.strategies.cycle import Regles

T0, PAS=1_700_000_000_000,900_000


def rejouer(budget, *, marge=None, gap=False, fee=0., spread=0., ordre="marche"):
    n=36
    ts=T0+np.arange(n)*PAS
    d=pd.DataFrame(dict(open=100.,high=104.,low=96.,close=100.),index=ts)
    if gap:
        d.iloc[17]=[60.,61.,59.,60.]
    s=Signals(np.arange(n)==15,np.zeros(n,bool),np.ones(n),6)
    r=Regles(ordre=ordre,frais=fee,frais_maker=fee,demi_ecart=spread,glissement=0)
    return simuler_portefeuille({"A":d},{"A":s},r,Parametres(fraction_position=budget/100),
                                 marge_stop=marge,pas_ms=PAS)


def test_achat_peut_passer_mais_stop_sous_minimum():
    assert rejouer(6.)["positions_cloturees"]==1
    r=rejouer(6.,marge=0)
    assert r["positions_cloturees"]==0 and r["valeur_finale"]==100
    assert r["refus"]["minimum_bitvavo"]==0
    assert r["protection_minimum"]["refus_stop_initial"]==1


def test_seuil_exact_sans_marge_et_limite_de_marge():
    assert rejouer(6.25,marge=0)["positions_cloturees"]==1
    assert rejouer(6.25,marge=.01)["positions_cloturees"]==0
    assert rejouer(6.3125,marge=.01)["positions_cloturees"]==1


@pytest.mark.parametrize("ordre",["marche","limite"])
def test_frais_et_spread_peuvent_rendre_le_stop_trop_petit(ordre):
    r=rejouer(6.26,marge=0,fee=.0025,spread=.001,ordre=ordre)
    assert r["protection_minimum"]["refus_stop_initial"]==1


def test_gap_de_prix_ne_devient_pas_une_garantie_de_revente():
    r=rejouer(8,marge=.01,gap=True)
    assert r["protection_minimum"]["refus_stop_initial"]==0
    [alert]=r["protection_minimum"]["sorties_sous_minimum"]
    assert alert["notionnel"]==pytest.approx(4.8)
    assert r["trades"][0].exit_px==60


def test_marge_invalide_refusee():
    with pytest.raises(ValueError,match="marge du stop invalide"):
        rejouer(8,marge=-.1)

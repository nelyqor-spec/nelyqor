"""Le budget frais compris n'est pas le notionnel demandé à l'exchange."""
import numpy as np
import pandas as pd
import pytest

from backend.research.portefeuille import Parametres, simuler_portefeuille
from backend.strategies.base import Signals
from backend.strategies.cycle import Regles


def rejouer(budget,frais,ordre="marche",max_exposure=.9):
    n=36
    ts=1_700_000_000_000+np.arange(n)*3_600_000
    df=pd.DataFrame(dict(open=100.,high=101.,low=99.,close=100.),index=ts)
    sig=Signals(np.arange(n)==15,np.zeros(n,bool),np.ones(n),2)
    p=Parametres(fraction_position=budget/100,exposition_max=max_exposure)
    r=Regles(ordre=ordre,frais=frais if ordre=="marche" else .05,
             frais_maker=frais if ordre=="limite" else .05,demi_ecart=0,glissement=0)
    return simuler_portefeuille({"A":df},{"A":sig},r,p)


@pytest.mark.parametrize("ordre,fee", [("marche",.0025),("limite",.0015),("marche",.004)])
def test_budget_5_eur_frais_compris_insuffisant(ordre,fee):
    r=rejouer(5.,fee,ordre)
    assert r["positions_cloturees"]==0 and r["valeur_finale"]==100
    assert r["refus"]["minimum_bitvavo"]==1


@pytest.mark.parametrize("ordre,fee", [("marche",.0025),("limite",.0015),("marche",0.)])
def test_notionnel_5_eur_plus_frais_suffit(ordre,fee):
    r=rejouer(5*(1+fee),fee,ordre)
    [t]=r["trades"]
    assert t.qty*t.entry_px==pytest.approx(5.)
    assert t.cost_eur==pytest.approx(5*(1+fee))


def test_ne_releve_pas_le_budget_au_dessus_du_plafond_exposition():
    r=rejouer(10.,.0025,max_exposure=.05)
    assert r["refus"]["minimum_bitvavo"]==1
    assert r["positions_cloturees"]==0

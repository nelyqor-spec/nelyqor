"""Une demi-position trop petite ne change ni cash ni stop."""
import numpy as np
import pandas as pd
import pytest

from backend.research.portefeuille import Parametres, simuler_portefeuille
from backend.strategies.base import Signals
from backend.strategies.cycle import Regles

T0,PAS=1_700_000_000_000,900_000


def scenario(budget, *, fee=.0025, second=False, sortie="partiel", ouverture_stop=101):
    n=29
    ts=T0+np.arange(n)*PAS
    bleu=pd.DataFrame(dict(open=100.,high=101.,low=99.,close=100.),index=ts)
    a=bleu.copy()
    a.iloc[16]=[101.,121.,101.,110.]
    a.iloc[17]=[ouverture_stop,102.,99.,101.]
    # Un partiel effectif aurait relevé le stop à 100 et quitté en t17.
    a.iloc[18:]=[105.,106.,104.,105.]
    df={"A":a}
    sig={"A":Signals(np.arange(n)==14,np.zeros(n,bool),np.ones(n),6)}
    if second:
        df["B"]=bleu
        sig["B"]=Signals(np.arange(n)==17,np.zeros(n,bool),np.ones(n),3)
    r=Regles(sortie=sortie,frais=fee,demi_ecart=0.,glissement=0.)
    return simuler_portefeuille(df,sig,r,Parametres(fraction_position=budget/100,max_positions=1),pas_ms=PAS)


def test_petit_partiel_impossible_fait_un_cycle_identique_au_standard():
    calc=scenario(6.)
    std=scenario(6.,sortie="standard")
    assert calc["ventes_partielles"]==[]
    assert calc["trades"]==std["trades"]
    assert calc["valeur_finale"]==pytest.approx(std["valeur_finale"])
    assert calc["partiels_non_protegeables"]==1


def test_solde_sous_minimum_au_stop_bloque_meme_si_la_vente_passait():
    assert 9.5/(1+.0025)*.5*1.10>5
    calc=scenario(9.5)
    assert calc["ventes_partielles"]==[]
    assert calc["trades"][0].exit_ts==T0+21*PAS


def test_seuil_exact_ne_bloque_pas_un_partiel_valide():
    calc=scenario(10.,fee=0.)
    assert calc["ventes_partielles"][0]["produit_eur"]==pytest.approx(5.5)
    assert calc["trades"][0].exit_ts==T0+17*PAS
    assert calc["partiels_non_protegeables"]==0


def test_refus_conserve_place_et_cash_pour_le_vrai_cycle():
    calc=scenario(6.,second=True)
    assert [t.market for t in calc["trades"]]==["A"]
    assert calc["refus"]["positions_max"]==1
    assert calc["especes"].loc[T0+18*PAS]==pytest.approx(94.)


def test_partiel_valide_puis_stop_libere_place_quand_il_a_lieu():
    calc=scenario(12.,second=True)
    assert [t.market for t in calc["trades"]]==["A","B"]
    assert calc["refus"]["positions_max"]==0

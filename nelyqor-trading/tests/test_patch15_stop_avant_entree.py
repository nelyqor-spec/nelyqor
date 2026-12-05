"""Le stop est observable avant l'entrée ; un gap n'est pas un achat à crédit."""
from dataclasses import replace

import numpy as np
import pandas as pd
import pytest

from backend.strategies.base import Signals
from backend.strategies.cycle import Regles, simuler

T0,PAS=1_700_000_000_000,900_000


def scene(o,low=None,ordre="marche", *, glissement=0, signal_continu=False):
    df=pd.DataFrame(dict(open=100.,high=101.,low=99.,close=100.),index=T0+PAS*np.arange(32))
    df.iloc[15]=[o,max(o+1, 96),o-.2 if low is None else low,o]
    i=np.arange(len(df))
    entry=(i==14)|(signal_continu & (i==15))
    sig=Signals(entry,np.zeros(len(df),bool),np.ones(len(df)),2)
    r=Regles(ordre=ordre,frais=0,demi_ecart=0,glissement=glissement,stop_atr=2.5)
    return df,sig,r


def calc(df,sig,r,active=False,horloge=True):
    c={}
    x=simuler(df,sig,replace(r,rejeter_stop_franchi=active),compteurs=c,pas_ms=PAS if horloge else None)
    return x,c


@pytest.mark.parametrize("ordre",["marche","limite"])
@pytest.mark.parametrize("horloge",[True,False])
def test_gap_avant_entree(ordre,horloge):
    args=scene(92.,ordre=ordre)
    y,_=calc(*args,horloge=horloge)
    assert len(y)==1 and y[0]["sortie"]==y[0]["entree"]==15
    x,c=calc(*args,active=True,horloge=horloge)
    assert not x and c["refus_stop_avant_entree"]==1


def test_prix_brut_egal_stop_meme_si_cout_le_releve():
    d,s,r=scene(95.,glissement=.01)
    x,_=calc(d,s,r)
    assert len(x)==1 and x[0]["px_entree"]>x[0]["stop_initial"]
    y,c=calc(d,s,r,active=True)
    assert not y and c["refus_stop_avant_entree"]==1


@pytest.mark.parametrize("ordre",["marche","limite"])
def test_stop_touche_seulement_apres_ouverture_ne_supprime_pas_la_perte(ordre):
    d,s,r=scene(99.,low=94.,ordre=ordre)
    a,_=calc(d,s,r)
    b,c=calc(d,s,r,active=True)
    assert a==b and len(b)==1 and b[0]["raison"]=="stop"
    assert c.get("refus_stop_avant_entree",0)==0


def test_limite_concue_sous_stop_ignoree_avant_attente():
    d,s,r=scene(92.,ordre="limite")
    r=replace(r,decalage_limite=.06)
    d.iloc[16]=[93.,94.,92.,93.]
    x,c=calc(d,s,r,active=True)
    assert not x and c["refus_stop_avant_entree"]==1


def test_signal_persistant_ne_reentre_pas_apres_gap_mais_nouveau_signal_si():
    d,s,r=scene(92.,signal_continu=True)
    i=np.arange(len(d))
    s=replace(s,entry=s.entry|(i==18))
    x,c=calc(d,s,r,active=True)
    assert [t["signal"] for t in x]==[18] and c["refus_stop_avant_entree"]==1


def test_limite_annulee_si_stop_touche_durant_attente_non_remplie():
    d,s,r=scene(97.,low=94.5,ordre="limite")
    d.iloc[16]=[96.,97.,93.,96.]
    r=replace(r,decalage_limite=.049,traverse=.01)
    x,_=calc(d,s,r)
    assert len(x)==1 and x[0]["entree"]==16
    y,c=calc(d,s,r,active=True)
    assert not y and c["refus_stop_avant_entree"]==1

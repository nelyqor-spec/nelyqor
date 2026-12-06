"""L'audit observe les refus sans changer le résultat du portefeuille."""
from collections import Counter
from dataclasses import replace

import numpy as np
import pandas as pd
import pytest

from backend.research.portefeuille import Parametres, simuler_portefeuille
from backend.strategies.base import Signals
from backend.strategies.cycle import Regles

T0, PAS = 1_700_000_000_000, 900_000


def scene(second_gain=True):
    i=np.arange(35)
    d=pd.DataFrame(dict(open=100.,high=101.,low=99.,close=100.),index=T0+i*PAS)
    b=d.copy()
    b.iloc[21:]=[110,111,109,110] if second_gain else [90,91,89,90]
    s={"A":Signals(i==14,np.zeros(len(i),bool),np.ones(len(i)),2),
       "B":Signals((i==15)|(i==19),np.zeros(len(i),bool),np.ones(len(i)),9)}
    r=Regles(frais=0,demi_ecart=0,glissement=0,stop_atr=40)
    return {"A":d,"B":b},s,r


@pytest.mark.parametrize("signe,euro",[(True,102.5),(False,97.5)])
def test_premier_candidat_refuse_masque_un_second_diagnostic(signe,euro):
    d,s,r=scene(signe)
    p=Parametres(max_positions=1)
    def calc(signaux):
        return simuler_portefeuille(d,signaux,r,p,pas_ms=PAS,audit_candidats=True)
    avant=calc(s)
    trace=avant["audit_candidats"]
    assert [(x["marche"],x["issue"]) for x in trace]==[("A","achete"),("B","positions_max")]
    assert trace[0]["sortie_proj"]<T0+20*PAS<trace[1]["sortie_proj"]
    s["B"]=replace(s["B"],entry=s["B"].entry & (d["B"].index!=T0+15*PAS))
    apres=calc(s)
    assert [(x["marche"],x["issue"]) for x in apres["audit_candidats"]]==[("A","achete"),("B","achete")]
    assert apres["trades"][1].entry_ts==T0+20*PAS
    assert avant["valeur_finale"]==100
    assert apres["valeur_finale"]==pytest.approx(euro)


def test_trace_agrege_les_issues_et_ne_change_rien():
    d,s,r=scene()
    p=Parametres(max_positions=1)
    args=(d,s,r,p)
    x=simuler_portefeuille(*args,pas_ms=PAS)
    y=simuler_portefeuille(*args,pas_ms=PAS,audit_candidats=True)
    assert "audit_candidats" not in x
    assert Counter(c["issue"] for c in y["audit_candidats"])==Counter(achete=1,positions_max=1)
    assert y["refus"]==x["refus"] and y["trades"]==x["trades"]
    pd.testing.assert_series_equal(y["valeur_liquidative"],x["valeur_liquidative"])


def test_trace_ne_confond_pas_refus_du_minimum_et_gain_potentiel():
    d,s,r=scene()
    p=Parametres(fraction_position=.05)
    res=simuler_portefeuille(d,s,replace(r,frais=.0025),p,pas_ms=PAS,audit_candidats=True)
    assert Counter(c["issue"] for c in res["audit_candidats"])==Counter(minimum_bitvavo=2)
    assert res["refus"]["minimum_bitvavo"]==2
    assert res["valeur_finale"]==100

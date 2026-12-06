"""Des actifs d'ancienneté différente partagent les mêmes coupures."""
import numpy as np
import pandas as pd

from backend.research import etude15 as E
from backend.strategies.base import Signals
from backend.strategies.cycle import Regles

T0, PAS = 1_700_000_000_000, 3_600_000


def heure(a):
    return T0 + a * PAS


def prix(a,b):
    return pd.DataFrame(dict(open=100., high=101., low=99., close=100.), index=heure(np.arange(a,b)))


def signal(df):
    i=np.arange(len(df))
    return Signals(i%11==0,np.zeros(len(df),bool),np.ones(len(df)),3)


def test_durees_inegales_embargo_global_et_sorties_bornees():
    data={"A":prix(0,1000), "B":prix(720,1200)}
    b=E.bornes_communes(data,PAS)
    assert b=={"construction":(heure(720),heure(860)),"validation":(heure(860),heure(930)),
               "finale":(heure(930),heure(1000))}
    for degrade in (False,True):
        r=E.evaluer(data, {"s":signal}, Regles(), degrade=degrade, pas_ms=PAS)["s"]
        for seg,positions in r.items():
            t,u=b[seg]
            assert {p["marche"] for p in positions}=={"A","B"}
            assert all(t<=p["ts_entree"]<=p["ts_sortie"]<u for p in positions)
        assert max(p["ts_sortie"] for p in r["construction"]) < min(p["ts_entree"] for p in r["validation"])
        assert max(p["ts_sortie"] for p in r["validation"]) < min(p["ts_entree"] for p in r["finale"])


def test_une_bougie_manquante_ne_deplace_pas_les_bornes():
    d={"A":prix(0,1000), "B":prix(720,1200)}
    b=E.bornes_communes(d,PAS)
    d["B"]=d["B"].drop(index=heure(860))
    assert b==E.bornes_communes(d,PAS)
    r=E.references(d,Regles(),pas_ms=PAS)
    assert [r[k]["marches"] for k in ("construction","validation","finale")]==[2,1,2]


def test_pas_de_plage_commune_ne_genere_pas_de_cycles():
    data={"A":prix(0,400), "B":prix(400,800)}
    assert E.bornes_communes(data,PAS)=={}
    assert all(not x for x in E.evaluer(data,{"s":signal},Regles(),pas_ms=PAS)["s"].values())


def test_amorcage_anterieur_possible_sortie_au_dela_non():
    data={"A":prix(0,1000), "B":prix(720,1200)}
    def long(df):
        s=signal(df)
        s.max_bars=25
        return s
    r=E.evaluer(data,{"s":long},Regles(),pas_ms=PAS)["s"]["finale"]
    assert r and all(row["ts_sortie"]<heure(1000) for row in r)

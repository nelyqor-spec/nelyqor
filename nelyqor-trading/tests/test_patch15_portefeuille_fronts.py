"""Labo : la décision d'achat ne doit pas consommer un cycle refusé."""
from dataclasses import replace

import numpy as np
import pandas as pd
import pytest

from backend.research.portefeuille import Parametres, simuler_portefeuille
from tests.test_patch15_portefeuille_audit_candidats import PAS, T0, scene


def run(d,s,r,**kw):
    return simuler_portefeuille(d,s,r,Parametres(max_positions=1),pas_ms=PAS,
                                fronts_independants=True,audit_candidats=True,**kw)


@pytest.mark.parametrize("gain, attendu", [(True,102.5),(False,97.5)])
def test_nouveau_signal_apres_refus_sans_supprimer_le_premier(gain,attendu):
    d,s,r=scene(gain)
    x=run(d,s,r)
    assert [(z["marche"],z["issue"],z["entree"]) for z in x["audit_candidats"]]==[
        ("A","achete",T0+15*PAS),("B","positions_max",T0+16*PAS),("B","achete",T0+20*PAS)]
    assert x["positions_cloturees"]==2
    assert x["valeur_finale"]==pytest.approx(attendu)


def test_persistance_ne_rearme_pas_apres_refus():
    d,s,r=scene()
    i=np.arange(len(d["B"]))
    s["B"]=replace(s["B"],entry=(i>=15)&(i<=19))
    x=run(d,s,r)
    assert [b["issue"] for b in x["audit_candidats"]]==["achete","positions_max"]


def test_nouvelle_entree_sur_marche_encore_detenu_refusee():
    d,s,r=scene()
    d.pop("A")
    s.pop("A")
    x=run(d,s,r)
    assert [b["issue"] for b in x["audit_candidats"]]==["achete","marche_deja_detenu"]
    assert x["positions_cloturees"]==1


def test_coupure_physique_et_logique_independantes_du_futur():
    d,s,r=scene()
    coupure=T0+21*PAS
    x=run(d,s,r,fin=coupure)
    y=run({m:df.loc[df.index<coupure] for m,df in d.items()},s,r,fin=coupure)
    pd.testing.assert_series_equal(x["valeur_liquidative"],y["valeur_liquidative"])
    assert x["audit_candidats"]==y["audit_candidats"]
    assert x["positions_ouvertes_fin"]==1


@pytest.mark.parametrize("switch", [{"ordre":"limite"},{"sortie":"partiel"},{"renouvellement":False}])
def test_modes_non_couverts_refuses(switch):
    d,s,r=scene()
    with pytest.raises(ValueError,match="fronts indépendants"):
        run(d,s,replace(r,**switch))


def test_pas_ms_obligatoire():
    d,s,r=scene()
    with pytest.raises(ValueError,match="fronts indépendants"):
        simuler_portefeuille(d,s,r,Parametres(),fronts_independants=True)

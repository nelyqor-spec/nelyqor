import numpy as np
import pandas as pd
import pytest

from backend.strategies.base import Signals
from backend.strategies.cycle import Regles, simuler

PAS = 900_000


def cas(idx, signal=1, max_bars=2):
    n = len(idx)
    df = pd.DataFrame(dict(open=100., high=101., low=100., close=100.), index=np.array(idx)*PAS)
    sig = Signals(np.arange(n)==signal, np.zeros(n,bool), np.ones(n),max_bars)
    return df, sig


def passe(df,sig,*,ordre="marche", calendrier=True, compteurs=None, ouvertes=None):
    return simuler(df,sig,Regles(ordre=ordre,ttl=2,stop_atr=100,demi_ecart=0,glissement=0),
                   atr_v=np.ones(len(df)), pas_ms=PAS if calendrier else None,
                   compteurs=compteurs, ouvertes=ouvertes)


@pytest.mark.parametrize("ordre", ["marche","limite"])
def test_continue_memes_cycles(ordre):
    df,sig = cas([0,1,2,3,4,5,6])
    df.loc[3*PAS,"low"] = 98
    [avant] = passe(df,sig,ordre=ordre,calendrier=False)
    [apres] = passe(df,sig,ordre=ordre)
    assert {k:apres[k] for k in avant} == avant
    assert apres["trou_donnees"] is False
    assert apres["duree_ms"] == 2*PAS


def test_pas_de_remplissage_limite_apres_expiration_sur_trou():
    df,sig = cas([0,1,2,5,6,7])
    df.loc[5*PAS,"low"] = 98
    assert passe(df,sig,ordre="limite",calendrier=False)[0]["entree"] == 3
    c = {}
    assert passe(df,sig,ordre="limite",compteurs=c) == []
    assert c == {"signaux":1,"entrees_indeterminees":1}


def test_limite_annulee_plutot_qu_un_fill_apres_trou_avant_expiration():
    df,sig = cas([0,1,3,4,5])
    df.loc[3*PAS,"low"] = 98
    c = {}
    assert passe(df,sig,ordre="limite",compteurs=c) == []
    assert c["entrees_indeterminees"] == 1


def test_limite_non_traversee_sur_fenetre_complete():
    df,sig = cas([0,1,2,3,5,6])
    c = {}
    assert passe(df,sig,ordre="limite",compteurs=c) == []
    assert c == {"signaux":1,"non_remplis":1}


def test_marche_sans_bougie_a_l_heure_prevue_indetermine():
    df,sig = cas([0,1,3,4,5])
    c = {}
    assert passe(df,sig,compteurs=c) == []
    assert c["entrees_indeterminees"] == 1


def test_sortie_a_premiere_ouverture_apres_echeance_sans_stop_intrabougie():
    df,sig = cas([0,1,2,5,6,7])
    df.loc[5*PAS,["open","high","low","close"]] = [80,81,1,79]
    [apres] = passe(df,sig)
    assert apres["entree"] == 2
    assert apres["sortie"] == 3
    assert apres["px_sortie"] == 80
    assert apres["raison"] == "durée maximale"
    assert apres["duree_ms"] == 3*PAS
    assert apres["sortie_ouverture"] and apres["trou_donnees"]


def test_trou_pendant_position_ouverte_marque():
    df,sig = cas([0,1,2,5,6],max_bars=20)
    o = []
    assert passe(df,sig,ouvertes=o) == []
    assert o[0]["trou_donnees"] is True


def test_grille_dupliquee_refusee():
    df,sig = cas([0,1,2,2,4,5])
    with pytest.raises(ValueError,match="hors grille"):
        passe(df,sig)


def test_portefeuille_signale_uniquement_cycles_avec_trou_acceptes():
    from backend.research.portefeuille import Parametres, simuler_portefeuille

    # Assez de bougies pour l'ATR. A et B se disputent une seule place.
    df, sig = cas([*range(19), 21, 22, 23], signal=17)
    r = simuler_portefeuille(dict.fromkeys(["B","A"],df), dict.fromkeys(["B","A"],sig),
                             Regles(stop_atr=100), Parametres(max_positions=1), pas_ms=PAS)
    assert r["positions_cloturees"] == 1
    assert r["refus"]["positions_max"] == 1
    assert r["horloge"]["cycles_avec_trou"] == [{"marche":"A","entree":18*PAS,"sortie":21*PAS}]


def test_catalogue_portefeuille_signale_entree_non_observable_sans_debit():
    from backend.research.portefeuille import Parametres, simuler_portefeuille

    df, sig = cas([*range(18), 21, 22, 23], signal=17)
    r = simuler_portefeuille({"A":df},{"A":sig},Regles(stop_atr=100),Parametres(),pas_ms=PAS)
    assert r["horloge"] == {"entrees_indeterminees":{"A":1},"cycles_avec_trou":[]}
    assert r["valeur_finale"] == 100
    assert r["positions_cloturees"] == 0

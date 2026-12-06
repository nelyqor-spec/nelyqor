"""Contrôles de causalité à données présentes inchangées."""
from dataclasses import replace

import numpy as np
import pandas as pd
import pytest

from backend.research.portefeuille import Parametres, simuler_portefeuille
from backend.strategies.base import Signals
from backend.strategies.cycle import Regles, simuler

T0, PAS = 1_700_000_000_000, 900_000


def scenario(n=36, signal=14, duree=3):
    i = np.arange(n)
    data = pd.DataFrame(dict(open=100., high=101., low=99., close=100.), index=T0+i*PAS)
    return data, Signals(i == signal, np.zeros(n, bool), np.ones(n), duree)


@pytest.mark.parametrize("ordre", ["marche", "limite"])
@pytest.mark.parametrize("futur", ["prolonge", "chute", "hausse"])
def test_cash_et_valeur_anterieurs_independants_du_futur(ordre, futur):
    df, sig = scenario(duree=12)
    borne = df.index[21]
    sig = replace(sig, entry=sig.entry | (df.index == df.index[19]))
    regs = Regles(ordre=ordre, sortie="partiel")
    p = Parametres()
    short_sig = Signals(sig.entry[:21], sig.exit[:21], sig.strength[:21], sig.max_bars)
    court = simuler_portefeuille({"A": df.iloc[:21]}, {"A": short_sig}, regs, p)
    if futur != "prolonge":
        df.loc[borne:, ["open", "high", "low", "close"]] = (10, 11, 9, 10) if futur=="chute" else (160, 161, 159, 160)
    long = simuler_portefeuille({"A": df}, {"A": sig}, regs, p)
    for k in ("especes", "valeur_liquidative"):
        pd.testing.assert_series_equal(court[k], long[k].loc[long[k].index < borne])
    assert [v for v in long["ventes_partielles"] if v["ts"] < borne] == court["ventes_partielles"]


@pytest.mark.parametrize("ordre", ["alphabetique", "inverse", "aleatoire"])
def test_insertion_dictionnaire_indifferente_a_departage_fixe(ordre):
    df, sig = scenario()
    def rejouer(marches):
        return simuler_portefeuille(dict.fromkeys(marches, df), dict.fromkeys(marches, sig), Regles(),
                                    Parametres(max_positions=2), departage=ordre, graine=17)
    x, y = rejouer(["A", "B", "C"]), rejouer(["C", "A", "B"])
    assert x["trades"] == y["trades"]
    assert x["refus"] == y["refus"]
    pd.testing.assert_series_equal(x["especes"], y["especes"])


def test_frais_croissants_sur_cycle_et_sortie_partielle_figes():
    df, sig = scenario(duree=2)
    df.iloc[16] = (101, 121, 101, 110)
    df.iloc[17] = (105, 106, 104, 105)
    x = []
    for fee in (0, .0005, .001, .002, .003, .005):
        [t] = simuler(df, sig, Regles(frais=fee, sortie="partiel", demi_ecart=0, glissement=0))
        x.append(t)
    assert len({(t["entree"], t["sortie"], t["partiel"]["barre"], t["px_entree"], t["px_sortie"]) for t in x}) == 1
    assert all(a["net"] > b["net"] for a,b in zip(x,x[1:]))

"""Ne pas confondre risque au cours et risque net de liquidation."""
from unittest import TestCase

import numpy as np
import pandas as pd

from backend.research.portefeuille import Parametres, simuler_portefeuille
from backend.strategies.base import Signals
from backend.strategies.cycle import Regles

M = "TEST-EUR"
T0 = 1_700_000_000_000
MS = 3_600_000


def rejouer(*, signal=13, duree=50, latence=1, capital=100):
    n = 30
    p = np.full(n, 100.0)
    d = pd.DataFrame(dict(open=p, high=p+1, low=p-1, close=p, volume=1), index=T0+np.arange(n)*MS)
    e = np.ones(n, bool) if signal is None else np.arange(n) == signal
    s = Signals(e, np.zeros(n,bool), np.ones(n), duree)
    r = Regles(frais=.0025, demi_ecart=.0005, glissement=.001, latence=latence)
    return simuler_portefeuille({M:d},{M:s},r,Parametres(capital=capital))


class DrawdownLiquidation(TestCase):
    def test_premiere_bougie_connait_deja_le_capital_meme_sans_latence(self):
        r = rejouer(signal=None,duree=1,latence=0)
        self.assertAlmostEqual(r["valeur"].iloc[0],100)
        self.assertEqual(r["trades"][0].entry_ts,T0+13*MS)
        self.assertAlmostEqual(r["valeur"].iloc[12],100)

    def test_position_ouverte_affiche_deux_baisses_et_reconcilie_la_fin(self):
        for capital in (100,500):
            r=rejouer(capital=capital)
            self.assertEqual(r["positions_ouvertes_fin"],1)
            self.assertLess(r["valeur_finale"], r["valeur"].iloc[-1])
            self.assertAlmostEqual(r["valeur_liquidative"].iloc[-1],r["valeur_finale"])
            self.assertAlmostEqual(r["baisse_max_liquidation"],r["valeur_finale"]/capital-1)
            self.assertLess(r["baisse_max_liquidation"],r["baisse_max"])

    def test_apres_sortie_les_deux_valeurs_sont_les_memes(self):
        r=rejouer(duree=1)
        self.assertEqual(r["positions_ouvertes_fin"],0)
        self.assertAlmostEqual(r["valeur_liquidative"].iloc[-1],r["valeur"].iloc[-1])
        self.assertAlmostEqual(r["valeur_liquidative"].iloc[-1],r["valeur_finale"])

    def test_cash_pas_de_couts_de_liquidation(self):
        r=rejouer(signal=-1)
        self.assertTrue(r["valeur_liquidative"].equals(r["valeur"]))
        self.assertEqual(r["baisse_max_liquidation"],0)

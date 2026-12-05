"""Le montant disponible à l'ouverture ne peut pas dépendre de la clôture future."""
from unittest import TestCase

import numpy as np
import pandas as pd

from backend.research.portefeuille import Parametres, simuler_portefeuille
from backend.strategies.base import Signals
from backend.strategies.cycle import Regles


def jouer(*, cloture_a=100, ouverture_a=100, manque_a=False, future_a=100):
    n = 36
    pas = 3_600_000
    t = 1_700_000_000_000 + np.arange(n) * pas
    d, signaux = {}, {}
    for nom, signal in [("A-EUR", 19), ("B-EUR", 20)]:
        o = np.full(n, 100.0)
        c = o.copy()
        if nom == "A-EUR":
            o[21], c[21] = ouverture_a, cloture_a
            o[22], c[22] = future_a, future_a
        df = pd.DataFrame({"open": o, "close": c, "high": np.maximum(o, c) + 1,
                           "low": np.minimum(o, c) - 1, "volume": 1.0}, index=t)
        if nom == "A-EUR" and manque_a:
            df = df.drop(t[21])
        d[nom] = df
        entree = df.index == t[signal]
        signaux[nom] = Signals(entree, np.zeros(len(df), bool), np.ones(len(df)), 8)
    regles = Regles(frais=0, demi_ecart=0, glissement=0, stop_atr=100)
    r = simuler_portefeuille(d, signaux, regles, Parametres())
    b = next(x for x in r["trades"] if x.market == "B-EUR")
    return b.cost_eur, float(r["valeur"].loc[t[21]])


class DimensionCausale(TestCase):
    def test_cloture_future_change_la_courbe_mais_pas_le_montant(self):
        bas, nav_bas = jouer(cloture_a=80)
        haut, nav_haut = jouer(cloture_a=120)
        self.assertAlmostEqual(bas, 25.0)
        self.assertAlmostEqual(haut, 25.0)
        self.assertAlmostEqual(nav_bas, 95.0)
        self.assertAlmostEqual(nav_haut, 105.0)

    def test_ouverture_deja_connue_change_le_montant(self):
        self.assertAlmostEqual(jouer(ouverture_a=80)[0], 23.75)
        self.assertAlmostEqual(jouer(ouverture_a=120)[0], 26.25)

    def test_ouverture_manquante_ne_prend_pas_le_prix_suivant(self):
        self.assertAlmostEqual(jouer(manque_a=True, future_a=80)[0], 25.0)
        self.assertAlmostEqual(jouer(manque_a=True, future_a=120)[0], 25.0)

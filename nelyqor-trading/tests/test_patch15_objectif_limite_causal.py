"""Ne pas utiliser le plus haut d'une bougie si l'achat limite est postérieur à son ouverture."""
from unittest import TestCase

import numpy as np
import pandas as pd

from backend.strategies.base import Signals
from backend.strategies.cycle import Regles, simuler


def rejouer(*, ordre="limite", open15=100, high15=101, low15=99, high16=101):
    n = 28
    opens = np.full(n, 100.0)
    highs, lows = opens + 1, opens - 1
    opens[15], highs[15], lows[15], highs[16] = open15, high15, low15, high16
    df = pd.DataFrame(dict(open=opens, high=highs, low=lows, close=100.0))
    signaux = Signals(np.arange(n) == 14, np.zeros(n, bool), np.ones(n), 2)
    regles = Regles(frais=0, frais_maker=0, demi_ecart=0, glissement=0, ordre=ordre, sortie="partiel")
    return simuler(df, signaux, regles)[0]


class ObjectifLimiteCausal(TestCase):
    def test_haut_ambigu_ne_change_pas_le_resultat_du_fill_intrabougie(self):
        bas, haut = rejouer(), rejouer(high15=120)
        self.assertEqual(bas["entree"], haut["entree"])
        self.assertAlmostEqual(bas["net"], haut["net"])
        self.assertAlmostEqual(haut["net"], 100/99.9-1)
        self.assertEqual(haut["raison"], "durée maximale")

    def test_haut_a_la_bougie_suivante_compte_encore(self):
        self.assertGreater(rejouer(high16=120)["net"], rejouer()["net"])

    def test_ordre_marche_a_l_ouverture_conserve_son_objectif(self):
        self.assertGreater(rejouer(ordre="marche", high15=120)["net"], 0)

    def test_limite_traversee_des_l_ouverture_conserve_son_objectif(self):
        self.assertGreater(rejouer(open15=99, low15=98, high15=120)["net"], rejouer()["net"])

    def test_stop_protecteur_reste_prioritaire_meme_bougie(self):
        r = rejouer(high15=120, low15=90)
        self.assertEqual(r["entree"], r["sortie"])
        self.assertEqual(r["raison"], "stop")
        self.assertLess(r["net"],0)

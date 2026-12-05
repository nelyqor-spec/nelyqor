"""Audit de sensibilité sur bougies synthétiques, sans valeur prédictive."""
from unittest import TestCase

import numpy as np
import pandas as pd

from backend.research.portefeuille import Parametres, simuler_portefeuille
from backend.strategies.base import Signals
from backend.strategies.cycle import Regles

MARCHES = ("A-EUR", "B-EUR", "C-EUR", "D-EUR", "XLM-EUR")
REGLES = Regles(stop_atr=100)


def jouer(capital=100, ordre="alphabetique", graine=0, *, max_positions=4, force_xlm=1.0, avec_xlm=True):
    n = 36
    ts = 1_700_000_000_000 + np.arange(n) * 3_600_000
    marches = MARCHES if avec_xlm else MARCHES[:-1]
    d, signaux = {}, {}
    for nom in marches:
        px = np.full(n, 100.0)
        px[22:] = {"A-EUR": 90.0, "XLM-EUR": 110.0}.get(nom, 100.0)
        d[nom] = pd.DataFrame({"open": px, "close": px, "high": px + 1,
                               "low": px - 1, "volume": 1.0}, index=ts)
        entree = np.arange(n) == 20
        force = force_xlm if nom == "XLM-EUR" else 1.0
        signaux[nom] = Signals(entree, np.zeros(n, bool), np.full(n, force), 3)
    return simuler_portefeuille(d, signaux, REGLES, Parametres(capital=capital, max_positions=max_positions),
                                departage=ordre, graine=graine)


def marches_pris(r):
    return {t.market for t in r["trades"]}


class Departage(TestCase):
    def test_le_tri_change_le_portefeuille_aux_deux_capitaux(self):
        for capital in (100, 500):
            a = jouer(capital)
            b = jouer(capital, "inverse")
            self.assertNotIn("XLM-EUR", marches_pris(a))
            self.assertIn("XLM-EUR", marches_pris(b))
            self.assertNotIn("A-EUR", marches_pris(b))
            self.assertLess(a["resultat_eur"], 0)
            self.assertGreater(b["resultat_eur"], 0)
            for x in (a, b):
                self.assertEqual(x["refus"]["positions_max"], 1)

    def test_la_graine_est_reproductible_mais_le_resultat_peut_varier(self):
        variantes = set()
        for graine in range(12):
            a, b = [jouer(100, "aleatoire", graine) for _ in range(2)]
            self.assertEqual(marches_pris(a), marches_pris(b))
            self.assertAlmostEqual(a["resultat_eur"], b["resultat_eur"])
            variantes.add(frozenset(marches_pris(a)))
        self.assertGreater(len(variantes), 1)

    def test_la_force_precede_le_departage(self):
        for ordre in ("alphabetique", "inverse", "aleatoire"):
            r = jouer(100, ordre, max_positions=1, force_xlm=2)
            self.assertEqual(marches_pris(r), {"XLM-EUR"})

    def test_exclusion_xlm_est_un_controle_distinct(self):
        for ordre in ("alphabetique", "inverse"):
            r = jouer(100, ordre, avec_xlm=False)
            self.assertEqual(marches_pris(r), set(MARCHES[:-1]))
            self.assertEqual(r["refus"]["positions_max"], 0)

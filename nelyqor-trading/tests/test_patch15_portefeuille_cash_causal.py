"""Chronologie du cash et des places dans un replay OHLC."""
from unittest import TestCase

import numpy as np
import pandas as pd

from backend.research.portefeuille import Parametres, simuler_portefeuille
from backend.strategies.base import Signals
from backend.strategies.cycle import Regles

PAS = 3_600_000
T0 = 1_700_000_000_000


def jouer(*, open_a=100, low_a=99, duree_a=8, signal_b=20,
          low_entree_a=99, ordre="marche"):
    n = 36
    idx = T0 + np.arange(n) * PAS
    d, signaux = {}, {}
    for nom, signal, duree in [("A-EUR", 19, duree_a), ("B-EUR", signal_b, 8)]:
        o = np.full(n, 100.0)
        low = o - 1
        if nom == "A-EUR":
            o[21], low[21], low[20] = open_a, low_a, low_entree_a
        d[nom] = pd.DataFrame({"open": o, "close": 100.0, "high": np.maximum(o, 100.0) + 1,
                               "low": low, "volume": 1.0}, index=idx)
        signaux[nom] = Signals(np.arange(n) == signal, np.zeros(n, bool), np.ones(n), duree)
    r = simuler_portefeuille(d, signaux, Regles(frais=0, frais_maker=0, demi_ecart=0,
                                             glissement=0, ordre=ordre),
                            Parametres(max_positions=1))
    return {t.market: t for t in r["trades"]}, r


class CashCausal(TestCase):
    def test_stop_intrabougie_ne_finance_pas_l_achat_a_l_ouverture(self):
        for low in (99, 90):
            tr, r = jouer(low_a=low)
            self.assertEqual(set(tr), {"A-EUR"})
            self.assertEqual(r["refus"]["positions_max"], 1)
        self.assertEqual(tr["A-EUR"].reason, "stop")

    def test_gap_stop_a_l_ouverture_libere_la_place(self):
        tr, r = jouer(open_a=90, low_a=89)
        self.assertEqual(tr["A-EUR"].reason, "stop")
        self.assertEqual(tr["A-EUR"].exit_ts, tr["B-EUR"].entry_ts)
        self.assertEqual(r["refus"]["positions_max"], 0)

    def test_sortie_programmee_a_l_ouverture_libere_la_place(self):
        tr, _ = jouer(duree_a=1)
        self.assertEqual(tr["A-EUR"].reason, "durée maximale")
        self.assertEqual(tr["A-EUR"].exit_ts, tr["B-EUR"].entry_ts)

    def test_cash_du_stop_est_disponible_a_la_bougie_suivante(self):
        tr, r = jouer(low_a=90, signal_b=21)
        self.assertEqual(tr["B-EUR"].entry_ts - tr["A-EUR"].exit_ts, PAS)
        self.assertEqual(r["refus"]["positions_max"], 0)

    def test_entree_et_stop_meme_bougie_ne_creent_pas_d_achat_orphelin(self):
        for ordre in ("marche", "limite"):
            tr, r = jouer(low_entree_a=90, signal_b=19, ordre=ordre)
            self.assertEqual(set(tr), {"A-EUR"})
            self.assertEqual(tr["A-EUR"].entry_ts, tr["A-EUR"].exit_ts)
            self.assertEqual(r["positions_ouvertes_fin"], 0)
            self.assertLess(r["resultat_eur"], 0)

    def test_limite_ne_suppose_pas_stop_execute_deja(self):
        tr, r = jouer(low_a=90, ordre="limite")
        self.assertEqual(set(tr), {"A-EUR"})
        self.assertEqual(r["refus"]["positions_max"], 1)

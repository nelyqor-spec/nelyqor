"""Une vente partielle libère du cash au bon moment et réduit la position."""
from unittest import TestCase

import numpy as np
import pandas as pd

from backend.research.portefeuille import Parametres, simuler_portefeuille
from backend.strategies.base import Signals
from backend.strategies.cycle import Regles

T0, PAS = 1_700_000_000_000, 3_600_000


def rejouer(*, duree=100, frais=0, signal_b=None, gap=False, plafond=.25, places=2):
    n = 28
    idx = T0 + np.arange(n)*PAS
    o = np.full(n, 100.0)
    c = o.copy()
    lo, h = o-1, o+1
    o[16], c[16], lo[16], h[16] = (120, 110, 110, 121) if gap else (101, 110, 101, 121)
    o[17:] = c[17:] = 105
    lo[17:], h[17:] = 104, 106
    data = {"A-EUR": pd.DataFrame(dict(open=o, high=h, low=lo, close=c), index=idx)}
    sigs = {"A-EUR": Signals(np.arange(n) == 14, np.zeros(n,bool), np.ones(n), duree)}
    if signal_b is not None:
        data["B-EUR"] = pd.DataFrame(dict(open=100., high=101., low=99., close=100.), index=idx)
        sigs["B-EUR"] = Signals(np.arange(n)==signal_b,np.zeros(n,bool),np.ones(n),2)
    regles = Regles(frais=frais, demi_ecart=0, glissement=0, sortie="partiel")
    p = Parametres(fraction_position=plafond, max_positions=places, reserve=0)
    return simuler_portefeuille(data,sigs,regles,p)


class PortefeuillePartiels(TestCase):
    def test_partiel_compte_meme_si_le_solde_est_encore_ouvert(self):
        r = rejouer()
        self.assertEqual(r["positions_ouvertes_fin"],1)
        self.assertEqual(r["positions_cloturees"],0)
        self.assertAlmostEqual(r["valeur_finale"],101.875)
        self.assertAlmostEqual(r["valeur_latente_fin"],13.125)
        self.assertAlmostEqual(r["produit_partiel_positions_ouvertes_fin"],13.75)
        self.assertAlmostEqual(r["especes"].loc[T0+15*PAS],75)
        self.assertAlmostEqual(r["especes"].loc[T0+16*PAS],88.75)

    def test_cycle_clos_frais_credites_une_seule_fois(self):
        r = rejouer(duree=2, frais=.0025)
        self.assertEqual(r["positions_ouvertes_fin"],0)
        self.assertEqual(r["positions_cloturees"],1)
        v = r["ventes_partielles"][0]
        tr = r["trades"][0]
        q = 25/(100*1.0025)
        attendu = q*.5*(110+105)*(1-.0025)
        fees = 25-q*100+q*.5*(110+105)*.0025
        self.assertAlmostEqual(v["qte"],q/2)
        self.assertAlmostEqual(v["produit_eur"],q*.5*110*(1-.0025))
        self.assertAlmostEqual(tr.proceeds_eur,attendu)
        self.assertAlmostEqual(tr.fees_eur,fees)
        self.assertAlmostEqual(r["frais_eur"],fees)
        self.assertAlmostEqual(r["valeur_finale"],75+attendu)
        self.assertAlmostEqual(r["especes"].iloc[-1],r["valeur_finale"])
        self.assertAlmostEqual(r["valeur_liquidative"].iloc[-1],r["valeur_finale"])

    def test_frais_partiels_ouverts_et_valeur_liquidative_reconcilies(self):
        r = rejouer(frais=.0025)
        q = 25/(100*1.0025)
        self.assertAlmostEqual(r["frais_eur"],25-q*100+q*.5*110*.0025)
        self.assertAlmostEqual(r["frais_positions_ouvertes_fin"],r["frais_eur"])
        self.assertAlmostEqual(r["valeur_finale"], 100-r["cout_positions_ouvertes_fin"]
                               +r["produit_partiel_positions_ouvertes_fin"]+r["valeur_latente_fin"])
        self.assertAlmostEqual(r["valeur_liquidative"].iloc[-1],r["valeur_finale"])

    def test_cash_partiel_intrabougie_pas_disponible_a_la_meme_ouverture(self):
        r = rejouer(signal_b=15, plafond=.90)
        self.assertEqual(r["positions_cloturees"],0)
        self.assertEqual(r["refus"]["minimum_bitvavo"],1)

    def test_cash_partiel_disponible_ensuite_sans_liberer_la_place(self):
        r = rejouer(signal_b=16, plafond=.90)
        self.assertEqual([x.market for x in r["trades"]],["B-EUR"])
        r = rejouer(signal_b=16, plafond=.90, places=1)
        self.assertEqual(r["positions_cloturees"],0)
        self.assertEqual(r["refus"]["positions_max"],1)

    def test_partiel_dont_objectif_est_franchi_a_l_ouverture_finance_ensuite(self):
        r = rejouer(signal_b=15, plafond=.90,gap=True)
        self.assertEqual([x.market for x in r["trades"]],["B-EUR"])
        self.assertTrue(r["ventes_partielles"][0]["ouverture"])

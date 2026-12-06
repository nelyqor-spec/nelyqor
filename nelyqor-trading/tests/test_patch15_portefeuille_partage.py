from dataclasses import replace
from itertools import product
from unittest import TestCase

import numpy as np
import pandas as pd

from backend.research.portefeuille import Parametres, simuler_portefeuille
from backend.strategies.base import Signals
from backend.strategies.cycle import Regles

H = 3_600_000

def jouer(*, p=Parametres(), groupes=(('A',1,20),('B',1,20)), policy='alphabetique',
          mode=True, regles=Regles(stop_atr=100), prior=1., futur=1., **kwargs):
    n=48
    j=np.arange(n)
    d={}
    signals={}
    for m, f, u in groupes:
        prices=np.full(n,100.)
        prices[22:]=100*(futur if m=='A' else prior)
        d[m]=pd.DataFrame(dict(open=prices, high=prices+1, low=prices-1,
                               close=prices, volume=np.ones(n)),index=j*H)
        signals[m]=Signals(j==u,np.zeros(n,bool),np.full(n,f),8)
    return simuler_portefeuille(d,signals,regles,p,pas_ms=H,partage_egalites=mode,
                                 departage=policy,audit_candidats=True,**kwargs)

def achats(result):
    return {t.market: t.cost_eur for t in result['trades']}

class Partage(TestCase):
    def test_partage_un_budget_sous_plafond_sans_preference(self):
        r=jouer(p=replace(Parametres(),exposition_max=.4),futur=.9)
        self.assertEqual(len(achats(r)),2)
        self.assertAlmostEqual(achats(r)['A'],achats(r)['B'])
        self.assertLess(achats(r)['A'],25.)
        note=r['valeur'].loc[21*H]
        cash=r['especes'].loc[21*H]
        self.assertLessEqual((note-cash)/note,.4+1e-12)

    def test_invariant_au_tri_et_aux_dictionnaires(self):
        g=(('A',1,20),('B',1,20),('C',1,20),('D',1,20))
        p=replace(Parametres(),exposition_max=.35)
        a=jouer(p=p,groupes=g,prior=1.08,futur=.9)
        for pol,rev in product(('alphabetique','inverse','aleatoire'),(False,True)):
            b=jouer(p=p,groupes=g[::-1] if rev else g,policy=pol,prior=1.08,futur=.9,graine=9)
            self.assertEqual(achats(a),achats(b))
            self.assertAlmostEqual(a['resultat_eur'],b['resultat_eur'])
            np.testing.assert_allclose(a['valeur_liquidative'],b['valeur_liquidative'])

    def test_une_place_pour_deux_noms_ne_choisit_personne(self):
        for cap in (100,500):
            r=jouer(p=Parametres(capital=cap,max_positions=1))
            self.assertEqual(r['refus']['egalite_places'],2)
            self.assertEqual(r['resultat_eur'],0.)

    def test_minimum_frais_inclus_peut_bloquer_un_lot_entier(self):
        p=replace(Parametres(),exposition_max=.10)
        r=jouer(p=p,regles=Regles(stop_atr=100,frais=.0025,demi_ecart=0.,glissement=0.))
        a=jouer(p=p,regles=Regles(stop_atr=100,frais=.0025,demi_ecart=0.,glissement=0.),mode=False)
        self.assertEqual(r['refus']['egalite_budget'],2)
        self.assertEqual(len(achats(a)),1)

    def test_une_force_superieure_reste_prioritaire(self):
        r=jouer(p=Parametres(max_positions=2),
                groupes=(('A',.8,20),('B',.8,20),('C',1,20)))
        self.assertEqual(set(achats(r)),{'C'})
        self.assertEqual(r['refus']['egalite_places'],2)

    def test_reserve_apres_frais(self):
        r=jouer(p=replace(Parametres(),reserve=.6,exposition_max=1.))
        cash=r['especes'].loc[21*H]
        v=r['valeur'].loc[21*H]
        self.assertAlmostEqual(cash/v,.6)

    def test_le_futur_ne_change_pas_les_montants(self):
        self.assertEqual(achats(jouer(futur=.8)),achats(jouer(futur=1.2)))

    def test_pas_de_variante_sur_limit(self):
        with self.assertRaises(ValueError):
            jouer(regles=Regles(ordre='limite'))

    def test_sans_egalite_meme_montant(self):
        group=(('A',1,20),('B',.9,20))
        a=jouer(groupes=group)
        b=jouer(groupes=group,mode=False)
        self.assertEqual(achats(a),achats(b))
        self.assertEqual(a['resultat_eur'],b['resultat_eur'])

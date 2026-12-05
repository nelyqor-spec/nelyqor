"""Ne pas apprendre un rendement fictif lorsque la trajectoire après entrée est inconnue."""
from dataclasses import replace
from unittest import TestCase

import numpy as np
import pandas as pd

from backend.portfolio.observation import evaluer_issues, synthese
from backend.strategies.base import Signals
from backend.strategies.horizons import HORIZONS

Q = 900_000
M = "ESSAI-EUR"


def fixture(exit_after=2):
    df = pd.DataFrame({"open": 100.0, "high": 101.0, "low": 99.0, "close": 100.0, "volume": 1.0},
                      index=np.arange(340, dtype=np.int64)*Q)
    df.loc[323*Q, ["open", "close", "high"]] = [110.0,110.0,111.0]
    df.loc[323*Q, "low"] = 109.0
    def signals(d):
        return Signals(np.zeros(len(d), bool), np.zeros(len(d), bool), np.ones(len(d)), exit_after)
    base = HORIZONS["court"]
    rules = replace(base.regles, frais=0.0, demi_ecart=0.0, glissement=0.0)
    hz = {"court": replace(base, regles=rules, strategies={"t": signals})}
    item = {"marche": M,"horizon":"court","strategie":"t","unite":"15m",
            "ts_signal":320*Q,"ts_obs":321*Q,"issue":None}
    etat={"observees":[item]}
    return df, hz, item, etat


def score(etat, df, hz):
    return evaluer_issues(etat,M,{"15m":df},hz)


class IssueGrille(TestCase):
    def test_trou_pendant_la_position_pas_de_resultat(self):
        df,hz,item,etat = fixture()
        self.assertEqual(score(etat, df.drop(index=322*Q), hz),0)
        self.assertIsNone(item["issue"])
        self.assertEqual(item["issue_indeterminee"]["premiere_bougie_manquante"],322*Q)
        self.assertEqual(synthese(etat),[])

    def test_a_la_limite_de_sortie_le_trou_reste_pertinent(self):
        df,hz,item,etat = fixture()
        self.assertEqual(score(etat, df.drop(index=323*Q), hz),0)
        self.assertEqual(item["issue_indeterminee"]["premiere_bougie_manquante"],323*Q)

    def test_retour_de_la_bougie_recalcule_une_seule_fois(self):
        df,hz,item,etat = fixture()
        self.assertEqual(score(etat, df.drop(index=322*Q), hz),0)
        self.assertIn("issue_indeterminee",item)
        self.assertEqual(score(etat, df, hz),1)
        self.assertAlmostEqual(item["issue"]["net"],0.10)
        self.assertNotIn("issue_indeterminee",item)
        self.assertEqual(score(etat, df, hz),0)
        self.assertEqual(synthese(etat)[0]["observations"],1)

    def test_stop_cache_par_le_trou_ne_devient_pas_un_gain(self):
        df,hz,item,etat = fixture()
        df.loc[322*Q,"low"] = 95.0
        df.loc[324*Q,["open","close","high","low"]] = [110.0,110.0,111.0,109.0]
        self.assertEqual(score(etat, df.drop(index=322*Q), hz),0)
        self.assertEqual(score(etat, df, hz),1)
        self.assertEqual(item["issue"]["raison"],"stop")
        self.assertAlmostEqual(item["issue"]["net"],-0.04)

    def test_trou_apres_sortie_ne_change_rien(self):
        df,hz,item,etat = fixture()
        self.assertEqual(score(etat, df.drop(index=325*Q), hz),1)
        self.assertAlmostEqual(item["issue"]["net"],0.10)

    def test_trou_avant_la_premiere_bougie_disponible_entree_inchangee(self):
        # Le choix existant du premier open disponible est distinct du contrôle de la durée détenue.
        df,hz,item,etat = fixture()
        self.assertEqual(score(etat, df.drop(index=321*Q), hz),1)
        self.assertEqual(item["issue"]["ts_bougie_entree"],322*Q)

    def test_stop_deja_connu_avant_trou(self):
        df,hz,item,etat = fixture()
        df.loc[321*Q,["open","low"]] = [92.0,91.0]
        self.assertEqual(score(etat, df.drop(index=322*Q), hz),1)
        self.assertEqual(item["issue"]["raison"],"stop")

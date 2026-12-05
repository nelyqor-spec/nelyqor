"""Une bougie absente ne prolonge ni ne décale un ordre limite fictif."""
from dataclasses import replace
from unittest import TestCase

from backend.portfolio.observation import synthese
from tests.test_patch15_issues_grille import Q, fixture, score


def sample(ttl=1, fill=322, obs=321*Q, latency=1):
    df,hz,item,etat=fixture()
    df["low"]=100.0
    df["high"]=101.0
    df["open"]=100.0
    df["close"]=100.0
    if fill is not None:
        df.loc[fill*Q,"low"]=99.0
    h=hz["court"]
    hz["court"]=replace(h,regles=replace(h.regles,ordre="limite",ttl=ttl,latence=latency))
    item["ts_obs"]=obs
    return df,hz,item,etat


class LimiteCalendaire(TestCase):
    def test_premiere_bougie_manquante_ne_prolonge_pas_ttl(self):
        df,hz,item,etat=sample()
        self.assertEqual(score(etat,df.drop(321*Q),hz),0)
        self.assertEqual(item["issue_indeterminee"]["reprise_observee"],322*Q)
        self.assertIsNone(item["issue"])
        self.assertEqual(synthese(etat),[])

    def test_bougie_intermediaire_manquante(self):
        df,hz,item,etat=sample(ttl=3,fill=323)
        self.assertEqual(score(etat,df.drop(322*Q),hz),0)
        self.assertEqual(item["issue_indeterminee"]["premiere_bougie_manquante"],322*Q)
        self.assertEqual(score(etat,df,hz),1)
        self.assertEqual(item["issue"]["ts_bougie_entree"],323*Q)

    def test_apres_expiration_sur_donnees_contigues(self):
        df,hz,item,etat=sample()
        self.assertEqual(score(etat,df,hz),0)
        self.assertIsNone(item["issue"])
        self.assertNotIn("issue_indeterminee",item)

    def test_restauration_reconnait_absence_de_remplissage(self):
        df,hz,item,etat=sample()
        self.assertEqual(score(etat,df.drop(321*Q),hz),0)
        self.assertIn("issue_indeterminee",item)
        self.assertEqual(score(etat,df,hz),0)
        self.assertNotIn("issue_indeterminee",item)

    def test_remplissage_contigu_admissible_apres_heure_de_decision(self):
        df,hz,item,etat=sample(ttl=2,fill=322,obs=321*Q+180_000)
        self.assertEqual(score(etat,df,hz),1)
        self.assertEqual(item["issue"]["ts_bougie_entree"],322*Q)

    def test_latence_degradee_plus_trou(self):
        df,hz,item,etat=sample(ttl=1,fill=324,obs=321*Q+180_000,latency=2)
        self.assertEqual(score(etat,df.drop(323*Q),hz),0)
        self.assertEqual(item["issue_indeterminee"]["premiere_bougie_manquante"],323*Q)

    def test_confirmation_avant_un_trou_posterieur(self):
        df,hz,item,etat=sample(ttl=6,fill=321)
        self.assertEqual(score(etat,df.drop(326*Q),hz),1)
        self.assertEqual(item["issue"]["ts_bougie_entree"],321*Q)

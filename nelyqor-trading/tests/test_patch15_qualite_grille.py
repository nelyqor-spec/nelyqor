"""Contrôle du temps réel des bougies, pas seulement des valeurs absentes dans une ligne."""
import unittest
from dataclasses import replace

import pandas as pd

from backend.portfolio.chaine import evaluer, qualite
from backend.strategies.horizons import HORIZONS

Q = 900_000


def rows(pas=Q):
    return pd.DataFrame([[100, 101, 99, 100, 1]] * 330,
                        index=range(0, 330*pas, pas),
                        columns=["open", "high", "low", "close", "volume"])


class TestGrille(unittest.TestCase):
    def test_trou_reel_et_non_nan(self):
        for step in (Q, 4*Q, 96*Q):
            df = rows(step)
            self.assertTrue(qualite(df, step, 330*step)[0])
            self.assertFalse(qualite(df.drop(320*step), step, 330*step)[0])

    def test_hors_zone_recente_et_borne(self):
        df = rows()
        self.assertTrue(qualite(df.drop(240*Q), Q, 330*Q)[0])
        self.assertTrue(qualite(df.drop(279*Q), Q, 330*Q)[0])
        self.assertFalse(qualite(df.drop(280*Q), Q, 330*Q)[0])

    def test_ordre_et_doublon(self):
        df = rows()
        self.assertFalse(qualite(df.iloc[[*range(328),329,328]], Q, 330*Q)[0])
        self.assertFalse(qualite(df.iloc[[*range(328),329,329]], Q, 330*Q)[0])

    def test_absence_ancienne_et_cours_incoherent_restent_bloques(self):
        df = rows()
        self.assertFalse(qualite(df, Q, 333*Q)[0])
        df.loc[329*Q, "open"] = float("nan")
        self.assertFalse(qualite(df, Q, 330*Q)[0])
        self.assertTrue(qualite(rows(), Q, 332*Q)[0])

    def test_ne_calcule_pas_la_strategie_si_les_bougies_manquent(self):
        def jamais(_):
            self.fail("la stratégie ne doit pas recevoir un trou récent")
        hz = {"court": replace(HORIZONS["court"], strategies={"jamais": jamais})}
        r = evaluer("ESSAI-EUR", {"15m": rows().drop(320*Q)}, None, None, 330*Q,
                    None, horizons=hz)
        self.assertFalse(r["achat"])
        self.assertEqual(len(r["etapes"]),1)
        self.assertEqual(r["etapes"][0]["statut"],"echec")

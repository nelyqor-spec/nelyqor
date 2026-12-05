"""L'instantané de l'observateur ne doit pas voir une bougie non clôturée."""
from dataclasses import replace

import pandas as pd
import pytest

from backend.core.config import HardLimits
from backend.portfolio.chaine import evaluer, qualite
from backend.portfolio.observation import ObservateurHorizons
from backend.strategies.horizons import HORIZONS, court_cassure_volume

M = "ESSAI-EUR"
NOW = 1_798_730_800_000 // 3_600_000 * 3_600_000


def donnees(pas):
    return pd.DataFrame(
        [[100., 100.5, 99.5, 100., 100.]] * 399 + [[100., 102.2, 99.5, 102., 400.]],
        columns=["open", "high", "low", "close", "volume"],
        index=range(NOW - 399 * pas, NOW + pas, pas),
    )


@pytest.mark.parametrize(("unite", "pas"), [("15m", 900_000), ("1h", 3_600_000)])
def test_snapshot_meme_resultat_sans_la_bougie_future(unite, pas):
    hz = {"essai": replace(HORIZONS["court"], unite=unite, ms_barre=pas,
                            strategies={"cassure": court_cassure_volume})}

    def lancer(df, now):
        obs = ObservateurHorizons(HardLimits.load(), horizons=hz)
        d1h = {M: df} if unite == "1h" else {}
        if unite == "15m":
            # Simule un cache rempli ou conservé avant un recul d'horloge.
            obs.mettre_en_cache(M, unite, [[t, *r] for t, r in zip(df.index, df.values, strict=True)],
                                NOW + pas)
        etat = {}
        resultat = obs.observer(etat, [M], d1h, {M: 5.}, {M: 5e6}, now)
        return resultat, etat

    complet = donnees(pas)
    ref, etat_ref = lancer(complet.iloc[:-1], NOW)
    test, etat = lancer(complet, NOW)
    assert test == ref
    assert etat["observees"] == etat_ref["observees"] == []
    assert etat["apprentissage"] == etat_ref["apprentissage"] == {}
    assert test["propositions"] == []
    positif, etat_positif = lancer(complet, NOW + pas)
    assert positif["resultats"][M]["etapes"][3]["statut"] == "ok"
    assert etat_positif["observees"][0]["ts_signal"] == NOW
    assert etat_positif["observees"][0]["ts_obs"] == NOW + pas


@pytest.mark.parametrize("pas", [900_000, 3_600_000, 86_400_000])
def test_qualite_ne_confond_pas_age_negatif_et_fraicheur(pas):
    df = donnees(pas)
    assert qualite(df.iloc[:-1], pas, NOW)[0]
    assert not qualite(df, pas, NOW)[0]
    assert qualite(df, pas, NOW + pas)[0]


def test_chaine_directe_refuse_la_bougie_en_cours():
    resultat = evaluer(M, {"15m": donnees(900_000)}, 5., 5e6, NOW, HardLimits.load())
    assert len(resultat["etapes"]) == 1
    assert "non clôturée" in resultat["etapes"][0]["detail"]
    assert resultat["achat"] is False

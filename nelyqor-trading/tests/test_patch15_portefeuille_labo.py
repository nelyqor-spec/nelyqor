"""PATCH 15 (contre-expertise) — comptabilité de portefeuille du laboratoire (capital limité, 100 € / 500 €)."""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from backend.research.portefeuille import HEBERGEMENT_EUR_MOIS, Parametres, simuler_portefeuille
from backend.strategies.base import Signals
from backend.strategies.cycle import Regles

H = 3_600_000


def df_lin(n, a=100.0, b=0.05, t0=1_700_000_000_000):
    c = a + b * np.arange(n)
    o = np.concatenate([[c[0]], c[:-1]])
    return pd.DataFrame({"open": o, "high": np.maximum(o, c) * 1.0005, "low": np.minimum(o, c) * 0.9995, "close": c,
                         "volume": 1.0}, index=pd.Index(t0 + H * np.arange(n), dtype="int64"))


def sig(n, pas=20, mb=10):
    e = np.arange(n) % pas == 0
    e[:20] = False
    return Signals(e, np.zeros(n, bool), np.ones(n), mb)


SANS = Regles(frais=0.0, demi_ecart=0.0, glissement=0.0, stop_atr=100)


def test_comptabilite_reconciliee_especes_positions_frais():
    d = {m: df_lin(400, b=0.05 * (k + 1)) for k, m in enumerate(("A-EUR", "B-EUR", "C-EUR"))}
    s = {m: sig(400) for m in d}
    r = simuler_portefeuille(d, s, Regles(stop_atr=100), Parametres(capital=100, fraction_position=0.3))
    tr = r["trades"]
    assert tr and r["positions_cloturees"] == len(tr)
    # valeur finale = capital + Σ résultats clôturés − coût des positions encore ouvertes + leur valeur nette de sortie
    somme = sum(t.proceeds_eur - t.cost_eur for t in tr)
    assert r["valeur_finale"] == pytest.approx(100 + somme - r["cout_positions_ouvertes_fin"] + r["valeur_latente_fin"])
    assert r["frais_eur"] == pytest.approx(sum(t.fees_eur for t in tr) + r["frais_positions_ouvertes_fin"])
    # la série de valeur part du capital et finit à la valeur au cours (avant coûts de sortie des positions ouvertes)
    v = r["valeur"]
    assert v.iloc[0] == pytest.approx(100) and r["valeur_finale"] <= v.iloc[-1] + 1e-9
    # positions simultanées sur plusieurs marchés
    assert len({t.market for t in tr}) == 3
    assert r["baisse_max"] <= 0


def test_minimum_bitvavo_jamais_arrondi_vers_le_haut_et_capital_limite():
    d = {"A-EUR": df_lin(400)}
    r = simuler_portefeuille(d, {"A-EUR": sig(400)}, SANS, Parametres(capital=15, fraction_position=0.25))
    assert r["positions_cloturees"] == 0 and r["refus"]["minimum_bitvavo"] > 0      # 3,75 € < 5 €
    assert r["valeur_finale"] == pytest.approx(15)
    many = {f"M{k}-EUR": df_lin(400) for k in range(6)}
    r2 = simuler_portefeuille(many, {m: sig(400) for m in many}, SANS, Parametres(capital=100, max_positions=4))
    assert r2["refus"]["positions_max"] > 0                                          # capital et places limités


def test_reinvestissement_et_reduction_apres_pertes():
    gain = df_lin(400, b=0.2)
    perte = df_lin(400, a=200, b=-0.2)
    up = simuler_portefeuille({"A-EUR": gain}, {"A-EUR": sig(400)}, SANS, Parametres(capital=100))
    down = simuler_portefeuille({"A-EUR": perte}, {"A-EUR": sig(400)}, SANS, Parametres(capital=100))
    cu = [t.cost_eur for t in up["trades"]]
    cd = [t.cost_eur for t in down["trades"]]
    assert cu[-1] > cu[0] and cd[-1] < cd[0]           # taille proportionnelle à la valeur actuelle
    assert up["resultat_eur"] > 0 > down["resultat_eur"] and down["baisse_max"] < -0.01


def test_position_ouverte_en_fin_d_etude_valorisee_avec_couts_de_sortie():
    d = {"A-EUR": df_lin(100)}
    e = np.zeros(100, bool)
    e[80] = True
    r = simuler_portefeuille(d, {"A-EUR": Signals(e, np.zeros(100, bool), np.ones(100), 50)}, Regles(stop_atr=100),
                             Parametres(capital=100))
    assert r["positions_cloturees"] == 0 and r["positions_ouvertes_fin"] == 1
    assert 0 < r["valeur_latente_fin"] and r["valeur_finale"] < 100 + r["valeur_latente_fin"]


def test_bilan_economique_hebergement_separe():
    d = {"A-EUR": df_lin(24 * 61)}
    r = simuler_portefeuille(d, {"A-EUR": sig(24 * 61)}, SANS, Parametres(capital=500))
    b = r["bilan_economique"]
    assert b["mois"] == pytest.approx(2.0, abs=0.05)
    assert b["hebergement_eur"] == pytest.approx(b["mois"] * HEBERGEMENT_EUR_MOIS, abs=0.05)
    assert b["resultat_apres_hebergement_eur"] == pytest.approx(r["resultat_eur"] - b["hebergement_eur"])
    assert r["resultat_eur"] == b["resultat_trading_eur"]                               # trading ≠ économique


def test_stop_dans_la_bougie_d_entree_comptabilise():
    """Contre-expertise : une position stoppée dans sa bougie d'entrée est ouverte PUIS fermée (jamais orpheline)."""
    n = 60
    c = np.full(n, 100.0)
    o = c.copy()
    lo = c * 0.999
    lo[31] = 80.0                                   # bougie d'entrée (signal 30) : chute sous le stop
    df = pd.DataFrame({"open": o, "high": c * 1.001, "low": lo, "close": c, "volume": 1.0},
                      index=pd.Index(1_700_000_000_000 + H * np.arange(n), dtype="int64"))
    e = np.zeros(n, bool)
    e[30] = True
    r = simuler_portefeuille({"A-EUR": df}, {"A-EUR": Signals(e, np.zeros(n, bool), np.ones(n), 10)}, Regles(),
                             Parametres(capital=100))
    assert r["positions_cloturees"] == 1 and r["positions_ouvertes_fin"] == 0
    assert r["trades"][0].reason == "stop" and r["valeur_finale"] < 100

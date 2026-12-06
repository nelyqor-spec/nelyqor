"""PATCH 16 — momentum relatif de laboratoire (R16) et témoins corrigés (N08). Aucune donnée réelle, aucun ordre."""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from backend.essai.momentum_relatif import (
    FACTEUR,
    Protocole,
    choisir,
    hasard_apparie,
    log_rendements,
    scores_a,
    simuler,
)
from backend.essai.temoins import achat_conservation_quantites_fixes, reequilibre_poids_egaux

Q = 900_000


def univers(n: int = 400, graine: int = 3, marches: tuple[str, ...] = ("ADA-EUR", "ETH-EUR", "SOL-EUR", "XRP-EUR")
            ) -> pd.DataFrame:
    rng = np.random.default_rng(graine)
    f = rng.normal(0, 0.003, n)
    out = {FACTEUR: 50_000 * np.exp(np.cumsum(f))}
    for i, m in enumerate(marches):
        b = 0.6 + 0.3 * i
        out[m] = (10 + i) * np.exp(np.cumsum(b * f + rng.normal(0.0002 * (i - 1), 0.004, n)))
    return pd.DataFrame(out, index=np.arange(n, dtype="int64") * Q + 1_760_000_000_000 // Q * Q)


# ---------------------------------------------------------------- causalité
def test_scores_et_choix_invariants_aux_donnees_futures():
    c = univers()
    p = Protocole()
    lr = log_rendements(c)
    for k in (80, 150, 260):
        futur = c.copy()
        futur.iloc[k + 1:] *= np.random.default_rng(k).uniform(0.5, 2.0, futur.iloc[k + 1:].shape)
        a, b = scores_a(lr, k, p), scores_a(log_rendements(futur), k, p)
        pd.testing.assert_frame_equal(a, b)
        assert choisir(a, "M1") == choisir(b, "M1")


def test_simulation_inchangee_si_l_on_ajoute_des_barres_apres_la_fin():
    c = univers(500)
    p = Protocole()
    court = simuler(c.iloc[:300], "M1", 0.0035, 100.0, p)
    long_ = simuler(c, "M1", 0.0035, 100.0, p, fin=300)
    assert court.resume() == long_.resume()


# ---------------------------------------------------------------- score résiduel (R01)
def test_le_score_retire_la_sensibilite_au_btc():
    p = Protocole(calib=60, signal=4)
    rng = np.random.default_rng(1)
    f = rng.normal(0, 0.004, 64)
    f[60:] = 0.005                                    # BTC +2 % sur la fenêtre de signal
    a = 2.0 * f + rng.normal(0, 1e-5, 64)             # β = 2
    b = 0.5 * f + rng.normal(0, 1e-5, 64)             # β = 0,5
    a[60:], b[60:] = 0.0075, 0.005                    # A +3 %, B +2 %
    lr = pd.DataFrame({FACTEUR: np.r_[np.nan, f], "A": np.r_[np.nan, a], "B": np.r_[np.nan, b]})
    sc = scores_a(lr, 64, p)
    assert sc.loc["A", "S"] == pytest.approx(-0.01, abs=2e-3)
    assert sc.loc["B", "S"] == pytest.approx(0.01, abs=2e-3)
    assert choisir(sc, "M1") == "B"                   # l'ordre absolu (A +3 % > B +2 %) est inversé par le résidu
    assert choisir(sc, "ABS") == "B"                  # ABS classe parmi les admissibles : A (S < 0) est refusé


def test_garde_absolue_et_abstention_en_cas_d_egalite():
    sc = pd.DataFrame({"S": [0.01, 0.02], "Z": [1.0, 1.0], "abs": [-0.01, 0.01], "beta": 1.0, "sigma": 0.01},
                      index=["A", "B"])
    assert choisir(sc, "M1") == "B"                   # A refusé : baisse absolue malgré une force relative positive
    eg = pd.DataFrame({"S": [0.02, 0.02], "Z": [1.0, 2.0], "abs": [0.01, 0.01], "beta": 1.0, "sigma": 0.01},
                      index=["A", "B"])
    assert choisir(eg, "M1") is None                  # aucune préférence alphabétique : abstention
    assert choisir(eg, "M2") == "B"


def test_barre_manquante_rend_le_marche_inadmissible_sans_imputation():
    c = univers()
    c.iloc[200, c.columns.get_loc("ETH-EUR")] = np.nan
    sc = scores_a(log_rendements(c), 202, Protocole())
    assert "ETH-EUR" not in sc.index and "ADA-EUR" in sc.index
    c2 = univers()
    c2.iloc[200, 0] = np.nan                           # facteur absent : aucun score à cet instant
    assert scores_a(log_rendements(c2), 202, Protocole()).empty


# ---------------------------------------------------------------- comptabilité
def test_couts_multiplicatifs_a_chaque_execution():
    c = univers()
    c.loc[:, :] = 100.0
    c[FACTEUR] = 100.0 * np.exp(np.cumsum(np.random.default_rng(0).normal(0, 0.002, len(c))))
    imp = {k: "ADA-EUR" for k in range(64, len(c))}
    r = simuler(c, "M1", 0.0035, 100.0, Protocole(), choix_impose=imp)
    assert r.achats > 3 and r.valeur_finale == pytest.approx(100.0 * (1 - 0.0035) ** (2 * r.achats))


def test_politique_b_supprime_les_allers_retours_sans_changer_le_resultat_brut():
    c = univers(600, graine=9)
    a = simuler(c, "M1", 0.0, 100.0, Protocole(politique="A"))
    b = simuler(c, "M1", 0.0, 100.0, Protocole(politique="B"))
    assert b.achats <= a.achats
    assert b.valeur_finale == pytest.approx(a.valeur_finale, rel=1e-9)   # R12 : même P&L à coût nul
    a35 = simuler(c, "M1", 0.0035, 100.0, Protocole(politique="A"))
    b35 = simuler(c, "M1", 0.0035, 100.0, Protocole(politique="B"))
    assert b35.valeur_finale >= a35.valeur_finale


def test_temoin_hasard_apparie_deterministe():
    c = univers(500)
    p = Protocole()
    ref = simuler(c, "M1", 0.0035, 100.0, p)
    h1 = hasard_apparie(c, ref, 0.0035, 100.0, p, tirages=10)
    h2 = hasard_apparie(c, ref, 0.0035, 100.0, p, tirages=10)
    assert h1 == h2 and 0.0 <= h1["part_au_moins_aussi_bons"] <= 1.0


# ---------------------------------------------------------------- témoins (N08)
def test_temoin_historique_etait_un_reequilibrage_et_non_un_achat_conservation():
    retour = pd.DataFrame({"A": [100.0, 200.0, 100.0], "B": [100.0, 50.0, 100.0]})
    tendance = pd.DataFrame({"A": [100.0, 200.0, 400.0], "B": [100.0, 100.0, 100.0]})
    for d, publie, fixe in ((retour, 1.5625, 1.0), (tendance, 2.25, 2.5)):
        historique = float((1 + d.pct_change().mean(axis=1).fillna(0)).cumprod().iloc[-1])
        assert historique == pytest.approx(publie)
        assert reequilibre_poids_egaux(d).iloc[-1] == pytest.approx(publie)
        assert achat_conservation_quantites_fixes(d).iloc[-1] == pytest.approx(fixe)
    stable = pd.DataFrame({"A": [100.0] * 3, "B": [100.0] * 3})
    assert achat_conservation_quantites_fixes(stable, frais=0.0025).iloc[-1] == pytest.approx(0.9975 ** 2)


def test_reequilibrage_avec_couts_est_inferieur_au_sans_couts():
    d = pd.DataFrame({"A": [100.0, 200.0, 100.0, 150.0], "B": [100.0, 50.0, 100.0, 80.0]})
    assert reequilibre_poids_egaux(d, cout=0.005).iloc[-1] < reequilibre_poids_egaux(d).iloc[-1]

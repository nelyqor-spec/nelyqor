"""PATCH 15 — positions indépendantes par horizon, thèse après clôture, chaîne de décision en 12 étapes."""
from __future__ import annotations

from decimal import Decimal as D

import numpy as np
import pandas as pd
import pytest

from backend.core.config import HardLimits
from backend.portfolio import chaine
from backend.portfolio import positions_horizon as P
from backend.portfolio import these as T


def _pos(i, mk="BTC-EUR", h="court terme", q="1", c="100"):
    return P.PositionH(f"simulation:{mk}:{h}:{i}", "simulation", mk, h, D(q), D(c), 0)


def test_deux_positions_par_crypto_horizons_differents():
    ps = [_pos(1)]
    assert P.peut_ouvrir(ps, "BTC-EUR", "court terme")[0] is False
    assert P.peut_ouvrir(ps, "BTC-EUR", "long terme")[0] is True
    ps.append(_pos(2, h="long terme"))
    ok, r = P.peut_ouvrir(ps, "BTC-EUR", "moyen terme")
    assert not ok and "maximum 2" in r
    assert P.peut_ouvrir(ps, "ETH-EUR", "moyen terme")[0]
    assert P.peut_ouvrir(ps, "BTC-EUR", "très long")[0] is False


def test_pas_de_double_vente_et_solde_reel_respecte():
    a, b = _pos(1, q="1"), _pos(2, h="long terme", q="2")
    ps = [a, b]
    assert P.quantite_vendable(ps, a.id, D("3"))[0] == D("1")
    b.vente_en_cours = D("2")                                    # vente de B en cours
    q, r = P.quantite_vendable(ps, a.id, D("2.5"))
    assert q == D("0.5") and "solde" in r                        # jamais vendre la quantité réservée par B
    assert P.quantite_vendable(ps, b.id, D("3"))[0] == 0         # aucun second ordre sur B
    P.repartir_execution(ps, a.id, D("0.5"))
    assert a.quantite == D("0.5") and a.cout_eur == D("50") and b.quantite == D("2") and b.cout_eur == D("100")
    with pytest.raises(ValueError):
        P.repartir_execution(ps, a.id, D("1"))


def test_migration_sans_horizon_invente():
    m = P.migrer({"BTC-EUR": {"quantite": "0.1", "cout_eur": "500", "ouverture_ms": 5, "premier_fill": "f1"},
                  "ETH-EUR": {"quantite": "0"}}, "simulation")
    assert len(m) == 1 and m[0].horizon == P.NON_DETERMINE and m[0].id == "simulation:BTC-EUR:nd:f1"
    assert m[0].quantite == D("0.1") and m[0].cout_eur == D("500")
    assert P.peut_ouvrir(m, "BTC-EUR", "long terme")[0] is False


def test_risque_portefeuille_plafonds_existants():
    lim = HardLimits.load()
    ps = [_pos(1, q="1")]
    r = P.risque_portefeuille(ps, {"BTC-EUR": D("90")}, D("100"), lim)
    assert r["fraction_exposee"] == D("0.9") and r["nouvelle_entree_autorisee"] is (D("0.9") <= lim.max_total_exposure_fraction
                                                                                      and D("0.9") <= lim.max_position_fraction * 2)
    assert "aucune tolérance" in r["limites"]


def test_these_comparee_apres_cloture_et_bilan_sans_modification():
    these = {"ts": 1000, "esperance_nette": 0.01, "scenario_defavorable": -0.02, "scenario_favorable": 0.04,
             "duree_estimee_h": 10, "horizon": "moyen terme"}
    t = T.trouver({"BTC-EUR|1000": these}, "BTC-EUR", 1000 + 30_000)
    assert t["esperance_nette"] == 0.01 and t["rattachement"].startswith("proximité")
    # rattachement EXACT par l'ordre exécuté ; la thèse d'un autre ordre n'est jamais attribuée à tort
    th = {"BTC-EUR|1000": {**these, "intent_id": "i-1"}, "BTC-EUR|2000": {**these, "ts": 2000, "intent_id": "i-2"}}
    assert T.trouver(th, "BTC-EUR", 900_000, "i-2")["ts"] == 2000
    assert T.trouver(th, "BTC-EUR", 1000 + 30_000, "i-9") is None
    assert T.trouver({"BTC-EUR|1000": these}, "ETH-EUR", 1000) is None
    assert T.trouver({"BTC-EUR|1000": these}, "BTC-EUR", 1000 + 3_600_000) is None
    c = T.comparer(these, 0.05, 5 * 3_600_000)
    assert c["dans_l_intervalle_10_90"] is False and c["ecart_a_l_esperance"] == pytest.approx(0.04)
    assert c["ecart_duree_h"] == pytest.approx(-5)
    assert "aucune comparaison" in T.comparer(these, None, None)["note"]
    assert "trop peu" in T.bilan([c] * 5)["conclusion"]
    b = T.bilan([c] * 25)
    assert b["part_dans_l_intervalle"] == 0 and "aucune stratégie n'est modifiée" in b["conclusion"]


def _marche(n, pas, now, seed=1):
    rng = np.random.default_rng(seed)
    c = 100 * np.exp(np.cumsum(rng.normal(0, 0.01, n)))
    o = np.concatenate([[c[0]], c[:-1]])
    idx = pd.Index([now - (n - i) * pas - pas for i in range(n)], dtype="int64")
    return pd.DataFrame({"open": o, "high": np.maximum(o, c) * 1.002, "low": np.minimum(o, c) * 0.998, "close": c,
                         "volume": 1000.0}, index=idx)


def test_chaine_conclut_sans_investissement_et_jamais_d_achat_non_autorise():
    now = 1_800_000_000_000
    lim = HardLimits.load()
    d = {"15m": _marche(1500, 900_000, now), "1h": _marche(1500, 3_600_000, now, 2), "1d": _marche(800, 86_400_000, now, 3)}
    r = chaine.evaluer("BTC-EUR", d, 5.0, 5e6, now, lim)
    assert r["achat"] is False and r["etapes"][0]["etape"] == 1
    assert [e["etape"] for e in r["etapes"]] == list(range(1, len(r["etapes"]) + 1))
    # données périmées : jamais présentées comme actuelles
    vieux = chaine.evaluer("BTC-EUR", d, 5.0, 5e6, now + 30 * 86_400_000, lim)
    assert vieux["conclusion"].startswith("aucun investissement") and "ancien cours" in vieux["etapes"][0]["detail"]
    # une stratégie validée MAIS non autorisée ne produit jamais d'achat : forçons une configuration et un avantage
    from backend.strategies.base import Signals
    from backend.strategies.cycle import Regles
    from backend.strategies.horizons import Horizon

    def toujours(df):
        e = np.zeros(len(df), bool)
        e[::15] = True
        e[-1] = True
        return Signals(e, np.zeros(len(df), bool), np.ones(len(df)), 5)

    hausse = d["1h"].copy()
    hausse["close"] = 100 * np.exp(np.arange(len(hausse)) * 0.002)
    hausse["open"] = hausse["close"].shift(1).fillna(hausse["close"].iloc[0])
    hausse["high"], hausse["low"] = hausse["close"] * 1.001, hausse["open"] * 0.999
    hz = {"moyen": Horizon("moyen terme", "1h", "1h", 3_600_000, Regles(), {"essai": toujours})}
    r2 = chaine.evaluer("BTC-EUR", {"1h": hausse}, 5.0, 5e6, now, lim, horizons=hz)
    assert r2["achat"] is False and r2["conclusion"].startswith("OBSERVATION") and len(r2["etapes"]) == 12
    r3 = chaine.evaluer("BTC-EUR", {"1h": hausse}, 5.0, 5e6, now, lim, autorisees=frozenset({"essai"}), horizons=hz)
    assert r3["achat"] is True
    # liquidité inconnue : refus
    assert chaine.evaluer("BTC-EUR", {"1h": hausse}, None, None, now, lim, horizons=hz)["achat"] is False

"""PATCH 20 — stratégies professionnelles expérimentales : désactivation, causalité, stops, séances, flux, paires."""
from __future__ import annotations

from datetime import UTC, datetime

import numpy as np
import pandas as pd
import pytest

from backend.core.config import load_strategy_params
from backend.models.regime_pro import regime_marche, superieur, vers_base
from backend.strategies import pro
from backend.strategies.base import build_strategies
from backend.strategies.cycle import Regles, simuler, stop_depart

Q = 15 * 60_000


def serie(n: int = 6000, pas: int = Q, seed: int = 3, debut: int = 1_700_000_000_000 // Q * Q) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    # marche aléatoire avec phases de tendance, de range et de compression (volatilité variable)
    vol = 0.002 * (1 + 0.8 * np.sin(np.arange(n) / 400.0) ** 2)
    deriv = 0.0004 * np.sin(np.arange(n) / 900.0)
    r = rng.normal(deriv, vol)
    c = 100 * np.exp(np.cumsum(r))
    o = np.r_[c[0], c[:-1]]
    h = np.maximum(o, c) * (1 + np.abs(rng.normal(0, vol)))
    lo = np.minimum(o, c) * (1 - np.abs(rng.normal(0, vol)))
    v = rng.lognormal(3, 0.6, n) * (1 + 3 * (np.abs(r) > 2 * vol))
    return pd.DataFrame({"open": o, "high": h, "low": lo, "close": c, "volume": v},
                        index=(debut + np.arange(n) * pas).astype("int64"))


def test_desactivees_et_absentes_du_moteur():
    assert pro.ACTIVES_PAR_DEFAUT is False
    noms = {s.name for s in build_strategies(load_strategy_params())}
    assert not noms & set(pro.STRATEGIES_PRO)
    assert set(pro.STRATEGIES_PRO) == {"break_retest", "liquidity_sweep", "vwap_pullback", "opening_range",
                                       "volume_profile", "mean_reversion_pro", "momentum_squeeze", "paires"}


@pytest.mark.parametrize("nom", ["break_retest", "liquidity_sweep", "vwap_pullback", "opening_range", "volume_profile",
                                 "mean_reversion_pro", "momentum_squeeze"])
def test_aucune_donnee_future(nom):
    """Les signaux jusqu'à t ne changent pas quand les bougies après t sont retirées (causalité stricte)."""
    df = serie()
    cls = pro.STRATEGIES_PRO[nom]
    complet = cls().signals(df)
    assert complet.entry.sum() > 0, f"{nom} : aucun signal sur la série de contrôle"
    for coupe in (2500, 4100, 5333):
        part = cls().signals(df.iloc[:coupe])
        np.testing.assert_array_equal(part.entry, complet.entry[:coupe], err_msg=nom)
        np.testing.assert_array_equal(part.exit, complet.exit[:coupe], err_msg=nom)
        s1, s2 = part.stop, complet.stop[:coupe]
        np.testing.assert_allclose(s1[part.entry], s2[part.entry], err_msg=nom)


def test_paires_causale_et_sans_signal_sans_partenaire():
    a, b = serie(3000, 3_600_000, seed=5), serie(3000, 3_600_000, seed=5)
    b["close"] = b["close"] * np.exp(np.random.default_rng(9).normal(0, 0.0005, len(b)))   # B ≈ A + bruit : cointégrées
    assert not pro.Paires().signals(a).entry.any()
    complet = pro.Paires(partenaire=b).signals(a)
    assert complet.entry.any()
    part = pro.Paires(partenaire=b.iloc[:2000]).signals(a.iloc[:2000])
    np.testing.assert_array_equal(part.entry, complet.entry[:2000])
    e = pro.ecart_paire(a, b)
    assert np.isnan(e["z"].to_numpy()[:720]).all()               # rien avant une fenêtre complète d'historique


def test_paire_longue_courte_theorique_paie_quatre_ordres():
    e = pd.DataFrame({"la": np.log([100.0, 100.0]), "lb": np.log([50.0, 50.0]), "beta": [1.0, 1.0]})
    assert pro.paire_longue_courte(e, 0, 1, 0.0025, 0.002) == pytest.approx(-2 * (0.0025 + 0.002))


def test_stop_structurel_borne_et_jamais_au_dessus_du_prix():
    c, lo, a = np.array([100.0]), np.array([99.0]), np.array([1.0])
    r = Regles(stop_mode="signal")
    assert stop_depart(c, lo, a, 0, r, 98.0) == 98.0
    assert stop_depart(c, lo, a, 0, r, 99.9) == 99.5            # au moins 0,5 ATR sous la clôture
    assert stop_depart(c, lo, a, 0, r, 80.0) == 95.0            # au plus 5 ATR
    assert stop_depart(c, lo, a, 0, r, 101.0) == 100 - 2.5      # niveau invalide : stop ATR
    assert stop_depart(c, lo, a, 0, r, float("nan")) == 97.5
    assert stop_depart(c, lo, a, 0, Regles(), 98.0) == 97.5     # règle du moteur inchangée


def test_simulation_utilise_le_stop_structurel():
    df = serie()
    sig = pro.LiquiditySweep().signals(df)
    cyc = simuler(df, sig, Regles(stop_mode="signal"), pas_ms=Q)
    assert cyc
    for x in cyc:
        i = x["signal"]
        assert x["stop_initial"] < df["close"].iloc[i]
        if np.isfinite(sig.stop[i]):
            assert x["stop_initial"] >= min(sig.stop[i], df["close"].iloc[i]) - 5 * 50  # borné, connu à i


def test_ouvertures_suivent_les_changements_d_heure():
    def heure(seance, jour):
        t0 = int(datetime(*jour, tzinfo=UTC).timestamp() * 1000)
        return [datetime.fromtimestamp(x / 1000, UTC).strftime("%H:%M")
                for x in pro.ouvertures_utc(seance, t0, t0) if x // 86_400_000 == t0 // 86_400_000]
    assert heure("europe", (2026, 1, 15)) == ["08:00"] and heure("europe", (2026, 7, 15)) == ["07:00"]
    assert heure("etats_unis", (2026, 1, 15)) == ["14:30"] and heure("etats_unis", (2026, 7, 15)) == ["13:30"]
    assert heure("asie", (2026, 1, 15)) == ["00:00"] and heure("asie", (2026, 7, 15)) == ["00:00"]
    assert heure("europe", (2026, 1, 17)) == []                 # samedi : pas de séance de référence


def test_unite_superieure_connue_seulement_a_sa_cloture():
    df = serie(40)
    h4 = superieur(df, 4 * 3_600_000, Q)
    m = vers_base(h4["high"].to_numpy(), h4.index.to_numpy(), df.index.to_numpy(), Q)
    idx = df.index.to_numpy()
    for t in range(len(df)):
        fins = h4.index.to_numpy()
        connues = fins[fins <= idx[t] + Q]
        if len(connues):
            assert m[t] == h4["high"].loc[connues[-1]]
            assert connues[-1] <= idx[t] + Q
        else:
            assert np.isnan(m[t])


def test_regime_causal_et_valeurs():
    df = serie()
    r = regime_marche(df)
    assert set(r) <= set(pro.SELECTION)
    np.testing.assert_array_equal(regime_marche(df.iloc[:3000]), r[:3000])
    assert {"haussier", "consolidation"} & set(r)


def test_selection_reste_en_euros_en_baisse_et_volatilite():
    assert pro.SELECTION["baissier"] == () and pro.SELECTION["volatilite_excessive"] == ()
    df = serie()
    sig = pro.MeanReversionPro().signals(df)
    reg = np.full(len(df), "baissier", dtype=object)
    assert not pro.filtrer_regime(sig, reg, "mean_reversion_pro").entry.any()


def test_flux_sans_transactions_ne_produit_aucun_signal():
    df = serie()
    assert not pro.VolumeProfile({"flux": True}).signals(df).entry.any()


def test_colonnes_flux_depuis_transactions():
    idx = (np.arange(8) * Q + 1_700_000_000_000 // Q * Q).astype("int64")
    tr = pd.DataFrame({"timestamp": [idx[1] + 7, idx[2] + 1, idx[2] + 5, idx[3] + 2, idx[6] + 9],
                       "amount": ["4", "1", "2", "0.5", "3"], "price": ["10"] * 5,
                       "side": ["buy", "buy", "sell", "buy", "sell"]})
    f = pro.colonnes_flux(tr, idx, Q)
    # hors période couverte, et premières/dernières bougies peut-être partielles : inconnu (jamais zéro inventé)
    assert np.isnan(f["delta"].to_numpy()[[0, 1, 6, 7]]).all()
    assert f["delta"].iloc[2] == -1 and f["delta"].iloc[3] == 0.5 and f["delta"].iloc[4] == 0
    assert f["achat"].iloc[2] == 1 and f["vente"].iloc[2] == 2


def test_profil_volume():
    h = np.array([10.0, 11, 12, 11, 10] * 4)
    lo = h - 1
    v = np.array([1.0, 1, 10, 1, 1] * 4)
    p = pro.profil_volume(h, lo, v)
    assert p and p["val"] <= p["poc"] <= p["vah"] and 11 <= p["poc"] <= 12


def test_preenregistrement_correspond_au_module():
    """Toute modification des règles après le gel doit être explicite : nouvelle empreinte, nouvelle date."""
    import hashlib
    import json
    from pathlib import Path
    racine = Path(__file__).resolve().parents[1]
    d = json.loads((racine / "reports" / "patch20" / "preenregistrement.json").read_text())
    assert d["empreinte_sha256"] == hashlib.sha256((racine / "backend/strategies/pro.py").read_bytes()).hexdigest()
    assert d["empreinte_regime_sha256"] == hashlib.sha256((racine / "backend/models/regime_pro.py").read_bytes()).hexdigest()
    assert d["selection_par_regime"] == {k: list(v) for k, v in pro.SELECTION.items()}


def test_etude_synthetique_bout_en_bout(tmp_path):
    import json
    import subprocess
    import sys
    from pathlib import Path
    racine = Path(__file__).resolve().parents[1]
    out = tmp_path / "e.json"
    p = subprocess.run([sys.executable, str(racine / "scripts" / "etude_patch20.py"), "--synthetique", "--out", str(out),
                        "--markets", "BTC-EUR,ETH-EUR,SOL-EUR", "--depuis", "1700100000000"],
                       capture_output=True, text=True, timeout=600, cwd=tmp_path)
    assert p.returncode == 0, p.stderr[-2000:]
    r = json.loads(out.read_text())
    assert "SYNTHÉTIQUE" in r["source"]
    for cle in ("ROBOT_A1_tous_signaux", "ROBOT_A2_filtre_moteur", "COMBI_selection_par_regime", "break_retest__degrade"):
        assert cle in r["variantes"] and "prospectif" in r["variantes"][cle]
    assert r["references"]["liquidites"]["rendement_net"] == 0.0
    assert "NON EXÉCUTABLE" in r["paires_longue_courte_THEORIQUE"]["avertissement"]

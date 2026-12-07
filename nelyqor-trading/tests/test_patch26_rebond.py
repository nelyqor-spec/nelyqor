"""PATCH 26 — variantes Rebound (laboratoire) : identité avec l'origine, causalité, pré-enregistrement, outils d'étude."""
from __future__ import annotations

import importlib.util
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from backend.strategies.base import Rebound
from backend.strategies.rebond import (
    PARAMS_ORIGINE,
    VARIANTES,
    ReboundVariante,
    caracteristiques,
    ecart_abdi_ranaldo,
)

RACINE = Path(__file__).resolve().parents[1]


def _bougies(n: int = 3000, graine: int = 7) -> pd.DataFrame:
    rng = np.random.default_rng(graine)
    r = rng.standard_t(3, n) * 0.012
    r[::400] -= 0.18                                    # chutes brutales pour déclencher des rebonds
    c = 100 * np.exp(np.cumsum(r))
    o = np.r_[c[0], c[:-1]]
    h = np.maximum(o, c) * (1 + rng.uniform(0, 0.01, n))
    lo = np.minimum(o, c) * (1 - rng.uniform(0, 0.01, n))
    v = rng.lognormal(3, 1, n)
    idx = pd.Index(1_600_000_000_000 + np.arange(n, dtype=np.int64) * 3_600_000, name="ts")
    return pd.DataFrame({"open": o, "high": h, "low": lo, "close": c, "volume": v}, index=idx)


def test_r0_identique_au_rebound_d_origine() -> None:
    df = _bougies()
    a = Rebound(dict(PARAMS_ORIGINE)).signals(df)
    b = ReboundVariante(VARIANTES["R0"]).signals(df)
    assert a.entry.sum() > 0
    assert (a.entry == b.entry).all() and (a.exit == b.exit).all() and a.max_bars == b.max_bars


@pytest.mark.parametrize("code", [c for c, v in VARIANTES.items() if v.min_drop == 0.12 and v.echelle == 1])
def test_variantes_confirment_seulement_le_signal_d_origine(code: str) -> None:
    df = _bougies()
    r0 = ReboundVariante(VARIANTES["R0"]).signals(df).entry
    v = ReboundVariante(VARIANTES[code]).signals(df).entry
    assert not (v & ~r0).any()                          # aucune entrée hors du signal d'origine


@pytest.mark.parametrize("code", list(VARIANTES))
def test_causalite_aucune_donnee_future(code: str) -> None:
    df = _bougies()
    s = ReboundVariante(VARIANTES[code])
    complet = s.signals(df).entry
    coupe = 2200
    futur = df.copy()
    futur.iloc[coupe + 1:, :4] *= 1.5                   # le futur change radicalement
    futur.iloc[coupe + 1:, 4] *= 10
    assert (s.signals(futur).entry[:coupe + 1] == complet[:coupe + 1]).all()
    assert (s.signals(df.iloc[:coupe + 1]).entry == complet[:coupe + 1]).all()


def test_caracteristiques_finies_et_bornees() -> None:
    f = caracteristiques(_bougies())
    clv = f["clv"][~np.isnan(f["clv"])]
    assert ((clv >= 0) & (clv <= 1)).all()
    assert ((f["part_up"] >= 0) & (f["part_up"] <= 1)).all()


def test_pre_enregistrement_fige() -> None:
    assert set(VARIANTES) == {"R0", "R0_8", "R0_16", "RA", "RB", "RC", "RD", "RT", "RE", "RF", "R15"}
    v = VARIANTES["RE"]
    assert (v.vrel_min, v.clv_min, v.capitulation_min) == (0.8, 0.5, 5.5)
    assert all(not getattr(v, "active", False) for v in VARIANTES.values())


def test_ecart_abdi_ranaldo_croit_avec_l_ecart() -> None:
    rng = np.random.default_rng(1)
    n = 5000
    mid = 100 * np.exp(np.cumsum(rng.normal(0, 0.002, n)))
    res = []
    for s in (0.001, 0.01):
        c = mid * (1 + s / 2 * rng.choice([-1, 1], n))
        h = np.maximum(c, mid * (1 + s / 2)) * 1.0005
        lo = np.minimum(c, mid * (1 - s / 2)) * 0.9995
        res.append(ecart_abdi_ranaldo(pd.DataFrame({"high": h, "low": lo, "close": c})))
    assert 0 <= res[0] < res[1]


def _etude():
    spec = importlib.util.spec_from_file_location("etude_patch26", RACINE / "scripts" / "etude_patch26.py")
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


def test_outils_statistiques() -> None:
    E = _etude()
    x = np.array([0.01, 0.02, -0.01, 0.03, 0.0, 0.015])
    m, t = E.t_groupe(x, np.arange(6))
    assert m == pytest.approx(x.mean()) and t > 0
    # erreurs regroupées : positions identiques du même jour ne comptent pas comme indépendantes
    _, t_meme_jour = E.t_groupe(np.r_[x, x], np.r_[np.arange(6), np.arange(6)])
    _, t_independant = E.t_groupe(np.r_[x, x], np.arange(12))
    assert t_meme_jour < t_independant
    # PBO : une configuration toujours meilleure -> aucun sur-apprentissage ; bruit pur -> environ 50 %
    mat = np.tile(np.arange(5, dtype=float)[:, None], (1, 8))
    assert E.pbo(mat) == 0.0
    bruit = np.random.default_rng(3).normal(size=(40, 8))
    assert 0.2 < E.pbo(bruit) < 0.8


def test_portefeuille_respecte_liquidites_et_minimum() -> None:
    E = _etude()
    H = 3_600_000
    tr = [{"marche": f"M{k}", "ts": k * H, "ts_sortie": k * H + 100 * H, "net": -0.05, "perte_stop": 0.05,
           "proba": None} for k in range(30)]
    r = E.portefeuille(tr, "fixe10")
    assert r["positions"] < 30 or r["final_eur"] > 0
    assert r["final_eur"] >= 500 * (1 - 0.05)          # jamais plus que les montants engagés
    assert E.portefeuille(tr, "adaptatif")["positions"] == 0   # sans probabilité démontrée : aucun achat

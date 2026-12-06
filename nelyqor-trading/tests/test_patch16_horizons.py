"""PATCH 16 — 21 horizons d'analyse : agrégation UTC causale (clôturé ET reçu), trous explicites, aucune
interpolation, horizons indisponibles refusés, trois paramètres distincts (sélection / surveillance / détention)."""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from backend.essai.horizons import (
    HORIZONS_MIN,
    ParametresHorizon,
    agreger,
    disponible,
    libelle,
    rendement_log,
    tableau_horizons,
)

M = 60_000
T0 = 1_760_000_000_000 // (1440 * M) * (1440 * M)  # minuit UTC


def source(n: int, pas_min: int = 1, retard_ms: int = 0) -> pd.DataFrame:
    idx = T0 + np.arange(n) * pas_min * M
    c = 100 + np.arange(n, dtype=float)
    return pd.DataFrame({"open": c, "high": c + 0.5, "low": c - 0.5, "close": c, "volume": 1.0,
                         "recu_ms": idx + pas_min * M + retard_ms}, index=pd.Index(idx, name="ts"))


def test_vingt_et_un_horizons():
    assert len(HORIZONS_MIN) == 21 and len(set(HORIZONS_MIN)) == 21
    assert HORIZONS_MIN[:8] == (1, 5, 10, 15, 20, 30, 40, 50)
    assert HORIZONS_MIN[8:20] == tuple(60 * h for h in range(1, 13)) and HORIZONS_MIN[20] == 1440
    assert libelle(40) == "40 min" and libelle(1440) == "24 h"
    # cadence source 1 min : tous disponibles ; 15 min : 1/5/10/20/40/50 min indisponibles (jamais approchés)
    assert all(disponible(h, 1) for h in HORIZONS_MIN)
    assert [h for h in HORIZONS_MIN if not disponible(h, 15)] == [1, 5, 10, 20, 40, 50]
    with pytest.raises(ValueError):
        agreger(source(10, 15), 20, 15, T0 + 10**9)


def test_agregation_ohlcv_alignee_utc():
    s = source(120)
    a = agreger(s, 30, 1, T0 + 120 * M)
    assert list(a.index) == [T0, T0 + 30 * M, T0 + 60 * M, T0 + 90 * M]
    assert a["complet"].all()
    r = a.loc[T0 + 30 * M]
    assert (r["open"], r["close"], r["high"], r["low"], r["volume"]) == (130, 159, 159.5, 129.5, 30)


def test_seau_non_cloture_ou_non_recu_exclu():
    s = source(120)
    a = agreger(s, 30, 1, T0 + 119 * M)        # le dernier seau (90-120) n'est pas clôturé
    assert int(a.index.max()) == T0 + 60 * M
    tard = source(120, retard_ms=3 * M)          # chaque bougie reçue 3 min après sa clôture
    b = agreger(tard, 30, 1, T0 + 121 * M)       # dernières bougies pas encore reçues : seau 90-120 inutilisable
    assert not b.loc[T0 + 90 * M, "complet"] and np.isnan(b.loc[T0 + 90 * M, "close"])
    assert rendement_log(b, 1) is None
    c = agreger(tard, 30, 1, T0 + 123 * M)       # tout est reçu : seau complet
    assert c.loc[T0 + 90 * M, "complet"] and c.loc[T0 + 90 * M, "close"] == 219


def test_trou_explicite_sans_interpolation():
    s = source(120).drop(index=T0 + 45 * M)      # une minute manquante dans le seau 30-60
    a = agreger(s, 30, 1, T0 + 120 * M)
    assert not a.loc[T0 + 30 * M, "complet"] and np.isnan(a.loc[T0 + 30 * M, "close"])
    assert a.loc[T0 + 60 * M, "complet"]
    assert rendement_log(a.loc[: T0 + 60 * M], 1) is None   # le trou bloque le calcul, jamais comblé
    # seau entièrement manquant : ligne présente, vide
    s2 = source(120).drop(index=[T0 + k * M for k in range(30, 60)])
    a2 = agreger(s2, 30, 1, T0 + 120 * M)
    assert T0 + 30 * M in a2.index and not a2.loc[T0 + 30 * M, "complet"]


def test_doublons_contradictoires_rejetes():
    s = source(60)
    dup = s.iloc[[10]].copy()
    dup["close"] = 999.0
    s = pd.concat([s, dup])
    a = agreger(s, 30, 1, T0 + 60 * M)
    assert not a.loc[T0, "complet"] and a.loc[T0 + 30 * M, "complet"]


def test_invariance_au_futur_et_tableau():
    s = source(3000)
    t = T0 + 1500 * M + 7 * M
    tab_court = tableau_horizons(s[s.index + M <= t], 1, t)  # exactement ce qui était connu à t
    tab_long = tableau_horizons(s, 1, t)
    assert tab_court == tab_long                 # ajouter le futur ne change rien
    assert set(tab_long) == set(HORIZONS_MIN)
    assert tab_long[60]["rendement"] == pytest.approx(np.log((100 + 1499) / (100 + 1439)))


def test_trois_parametres_distincts():
    p = ParametresHorizon(selection_min=240, surveillance_min=15, detention_max_min=720)
    assert (p.selection_min, p.surveillance_min, p.detention_max_min) == (240, 15, 720)
    with pytest.raises(ValueError):
        ParametresHorizon(selection_min=90, surveillance_min=15, detention_max_min=60)


def test_tableau_borne_identique_au_calcul_complet():
    s = source(3000)
    t = T0 + 2999 * M
    tab = tableau_horizons(s, 1, t)
    for h in HORIZONS_MIN:
        a = agreger(s, h, 1, t)
        attendu = rendement_log(a, 1)
        assert tab[h]["rendement"] == (pytest.approx(attendu) if attendu is not None else None)
        assert tab[h]["trou"] == bool(len(a) and not a["complet"].iloc[-1])


def test_tableau_trou_et_doublon_dans_le_dernier_seau():
    t = T0 + 120 * M
    trou = tableau_horizons(source(120).drop(index=T0 + 100 * M), 1, t)
    assert trou[30]["trou"] is True and trou[30]["rendement"] is None
    assert trou[60]["trou"] is True and trou[1]["rendement"] is not None
    s = source(120)
    dup = s.iloc[[115]].copy()
    dup["close"] = 1.0
    d = tableau_horizons(pd.concat([s, dup]), 1, t)
    assert d[5]["trou"] is True and d[30]["trou"] is True    # doublon contradictoire : seau invalide

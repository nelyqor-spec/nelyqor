"""PATCH 19 — invariants de risque, frais sans double comptage, absence de données futures, progression des stops,
stratégie Bollinger expérimentale."""
from __future__ import annotations

import json
import shutil
import subprocess
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import pandas as pd
import pytest

from backend.core.config import HardLimits
from backend.core.num import D
from backend.market_data.models import MarketInfo
from backend.portfolio.decision import (
    _j_fraction,
    _scenarios_ponderes,
    budget_risque_arrondi,
    cout_aller_retour,
    objectifs_prix,
    perte_au_stop,
)
from backend.portfolio.sizing import size_buy
from backend.runner import invariants_achat
from backend.strategies.base import Signals
from backend.strategies.bollinger import ACTIVE_PAR_DEFAUT, BollingerCassure, bandes
from backend.strategies.cycle import Regles, prix_de_revient, simuler, stop_securise
from tests.conftest import BTC_RAW

BTC = MarketInfo.from_bitvavo(BTC_RAW)


def _kw(**over: Any) -> dict[str, Any]:
    kw: dict[str, Any] = dict(equity=D(110), available_quote=D(110), current_exposure=D(0), position_value=D(0),
                              risk=30, confidence=50, limits=HardLimits.load(), market=BTC, fee_rate=D("0.0025"),
                              depth_quote=D(1_000_000), stress_loss_frac=D("0.15"), max_stress_loss_eur=D("5.5"),
                              optimizer_target=D("3.20"), round_up_to_min=True, min_protegeable=D("5.46"))
    kw.update(over)
    return kw


# ---------------------------------------------------------------- 2. cohérence du risque (cas BCH 3,20 € → 5,46 €)
def test_cas_bch_arrondi_refuse_si_minimum_au_dessus_du_budget_de_risque():
    r = size_buy(**_kw(budget_arrondi=D("4.00")))
    assert r.amount_quote == 0 and r.binding == "budget_risque"
    assert "budget de risque" in " ".join(r.reasons) and "aucun arrondi" in " ".join(r.reasons)


def test_cas_bch_arrondi_accepte_dans_le_budget():
    r = size_buy(**_kw(budget_arrondi=D("6.00")))
    assert r.amount_quote >= D("5.46") and r.binding == "minimum_protegeable"
    assert "budget de risque respectés" in " ".join(r.reasons)


def test_arrondi_ne_contourne_plus_le_plafond_de_risque_45_sur_100():
    # risque 60/100 : plafond = 110 × 0,5 × 0,4² × 0,5 = 4,40 € < 5,46 € ; avant, l'arrondi l'ignorait (plafonds « durs »)
    assert size_buy(**_kw(risk=60, round_up_to_min=True, budget_arrondi=None, max_stress_loss_eur=D(50))).binding \
        == "budget_risque"
    r = size_buy(**_kw(risk=60, optimizer_target=D("3.20"), budget_arrondi=None))
    assert r.amount_quote == 0 and r.binding == "budget_risque"
    assert any("45" in x for x in r.reasons)


def test_budget_de_risque_respecte_kelly_plafond_et_objectif_j():
    rng = np.random.default_rng(3)
    net = rng.normal(0.03, 0.05, 80)
    eq = D(110)
    b = budget_risque_arrondi(net, eq, D("20"), lam=0.1, gamma=0.5, uncertainty=0.3)
    assert D(0) < b <= D("20")
    scen, w, mu = _scenarios_ponderes(net)
    m_w = float(np.sum(w * scen))
    v_w = float(np.sum(w * (scen - m_w) ** 2)) * len(net) / (len(net) - 1)
    f = float(b / eq)
    assert f <= 0.5 * m_w / v_w + 1e-9                                  # au plus ½ Kelly plein
    assert _j_fraction(scen, w, mu, f, 0.1, 0.5, 0.3) > 0                # rester en euros n'est pas préférable
    assert budget_risque_arrondi(rng.normal(-0.01, 0.05, 80), eq, D("20")) == 0  # espérance négative : aucun budget
    assert budget_risque_arrondi(net[:10], eq, D("20")) == 0             # trop peu de cycles


def test_invariants_avant_soumission():
    ok = {"methode": "cycle complet (PATCH 15)", "t_statistique": 4.1, "seuil_t": 3.95, "esperance_nette": 0.004,
          "perte_estimee_au_stop_eur": 0.4, "budget_perte_eur": 5.5, "stop": 400.0, "prix_reference_achat": 430.0}
    assert invariants_achat(SimpleNamespace(details=ok)) is None
    assert "t = 0.29" in invariants_achat(SimpleNamespace(details={**ok, "t_statistique": 0.29}))
    assert invariants_achat(SimpleNamespace(details={**ok, "esperance_nette": 0.0}))
    assert invariants_achat(SimpleNamespace(details={**ok, "perte_estimee_au_stop_eur": 6.0}))
    assert invariants_achat(SimpleNamespace(details={**ok, "stop": 431.0}))
    # autres chemins (événementiel, horizon) : non concernés par ces invariants
    assert invariants_achat(SimpleNamespace(details={"methode": "chaîne 12 étapes (PATCH 15)"})) is None


# ---------------------------------------------------------------- 1. formules : frais sans omission ni double comptage
def test_objectif_statistique_correspond_a_un_rendement_net_exact():
    r = Regles(frais=0.0025, demi_ecart=0.0005, glissement=0.001)
    rt = cout_aller_retour(r)
    net = np.linspace(-0.07, 0.03, 40)
    o = objectifs_prix(net, 100.0, rt)
    assert o is not None and o["formule"] == 2
    # achat au dernier prix (coûts d'entrée), revente au prix objectif (coûts de sortie) : résultat NET = 75e centile
    c = r.demi_ecart + r.glissement
    px_e = 100.0 * (1 + c)
    net_obj = o["prix_favorable"] * (1 - c) * (1 - r.frais) / (px_e * (1 + r.frais)) - 1
    assert net_obj == pytest.approx(o["favorable"], abs=1e-7)
    # l'ancienne formule (dernier × (1 + net)) sous-estimait l'objectif d'environ un coût aller-retour
    assert o["prix_favorable"] / (100.0 * (1 + o["favorable"])) - 1 == pytest.approx(rt, rel=1e-6)


def test_perte_au_stop_inclut_frais_et_glissement():
    p = perte_au_stop(100.0, 93.14, 0.002, 0.0025)
    assert p == pytest.approx(1 - 93.14 * 0.998 * 0.9975 / (100 * 1.002 * 1.0025))
    assert p > 0.0686                                                  # plus que la seule variation du prix


def test_prix_de_revient_donne_un_resultat_net_nul():
    r = Regles()
    px_e, fe = 100.0, r.frais
    pr = prix_de_revient(px_e, fe, r)
    sortie = pr * (1 - r.demi_ecart - r.glissement)
    assert sortie * (1 - r.frais) / (px_e * (1 + fe)) - 1 == pytest.approx(0.0, abs=1e-12)


# ---------------------------------------------------------------- stops : jamais baissés, jamais rétroactifs
def test_stop_securise_ne_baisse_jamais():
    r = Regles(sortie="securise_suiveur", securisation_atr=1.0, activation_atr=1.0, suiveur_atr=2.0)
    stop, plus_haut = 90.0, 100.0
    for ph in (100, 103, 106, 104, 101, 99, 110, 108):
        plus_haut = max(plus_haut, ph)
        nouveau = stop_securise(stop, 100.0, r.frais, plus_haut, 2.0, r)
        assert nouveau >= stop
        stop = nouveau
    assert stop >= prix_de_revient(100.0, r.frais, r)


def _df(rows: list[tuple[float, float, float, float]]) -> pd.DataFrame:
    o, h, lo, c = (np.asarray(x, dtype=float) for x in zip(*rows, strict=True))
    return pd.DataFrame({"open": o, "high": h, "low": lo, "close": c, "volume": np.ones(len(o))})


def test_stop_releve_a_la_cloture_non_execute_dans_la_meme_bougie():
    # bougie 3 : clôture haute (relève le stop) mais son plus bas est sous le NOUVEAU stop : aucune sortie rétroactive
    rows = [(100, 101, 99, 100)] * 2 + [(100, 101, 99.5, 100), (100, 112, 100.5, 111), (111, 111.5, 110, 110.5)]
    df = _df(rows)
    a = np.full(len(df), 1.0)
    sig = Signals(np.array([False, True, False, False, False]), np.zeros(5, bool), np.ones(5), 100)
    r = Regles(sortie="suiveur_active", activation_atr=1.0, suiveur_atr=1.0, latence=1)
    cyc = simuler(df, sig, r, atr_v=a)
    # la bougie 3 (plus bas 100,5) n'est PAS sortie par le stop relevé à sa propre clôture (111 − 1 = 110) ;
    # la sortie a lieu à la bougie 4, dont le plus bas touche ce stop
    assert len(cyc) == 1 and cyc[0]["raison"] == "stop" and cyc[0]["sortie"] == 4
    assert cyc[0]["px_sortie"] == pytest.approx(110 * (1 - r.demi_ecart - r.glissement))


def test_regle_standard_inchangee_par_les_options_ajoutees():
    rng = np.random.default_rng(5)
    c = 100 * np.exp(np.cumsum(rng.normal(0, 0.01, 800)))
    df = pd.DataFrame({"open": np.r_[c[0], c[:-1]], "high": c * 1.004, "low": c * 0.996, "close": c,
                       "volume": np.ones(800)})
    ent = rng.random(800) < 0.05
    sig = Signals(ent, rng.random(800) < 0.05, np.ones(800), 48)
    base = simuler(df, sig, Regles())
    avec = simuler(df, sig, replace(Regles(), activation_atr=9.0, securisation_atr=9.0, structure_n=3))
    assert [x["net"] for x in base] == [x["net"] for x in avec]


# ---------------------------------------------------------------- 3. Bollinger expérimentale
def _serie(n: int = 400, seed: int = 1) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    c = 100 * np.exp(np.cumsum(rng.normal(0, 0.012, n)))
    idx = (1_700_000_000_000 + np.arange(n) * 3_600_000).astype("int64")
    return pd.DataFrame({"open": np.r_[c[0], c[:-1]], "high": c * 1.003, "low": c * 0.997, "close": c,
                         "volume": np.ones(n)}, index=idx)


def test_bollinger_desactivee_par_defaut_et_hors_du_moteur():
    assert ACTIVE_PAR_DEFAUT is False
    from backend.core.config import load_strategy_params
    from backend.strategies.base import build_strategies
    assert all(s.name != "bollinger_experimental" for s in build_strategies(load_strategy_params()))


def test_bollinger_convention_ecart_type_de_population():
    c = np.arange(1.0, 41.0)
    lo, m, hi = bandes(c, 20, 2.0)
    w = c[20:40]
    assert m[-1] == pytest.approx(w.mean()) and hi[-1] == pytest.approx(w.mean() + 2 * w.std(ddof=0))
    assert np.isnan(m[18])                                              # données insuffisantes : pas de bande


def test_bollinger_signal_de_croisement_sans_donnees_futures():
    df = _serie()
    s = BollingerCassure({"sortie": "sma_confirmee"})
    sig = s.signals(df)
    c = df["close"].to_numpy()
    lo, m, hi = bandes(c, 20, 2.0)
    for t in np.flatnonzero(sig.entry):
        assert c[t] > hi[t] and c[t - 1] <= hi[t - 1]
    # modifier l'avenir ne change aucun signal passé
    futur = df.copy()
    futur.iloc[300:, futur.columns.get_loc("close")] *= 1.5
    sig2 = s.signals(futur)
    assert (sig.entry[:300] == sig2.entry[:300]).all() and (sig.exit[:300] == sig2.exit[:300]).all()
    assert sig.entry.any()


def test_bollinger_aucun_signal_sur_rupture_de_grille():
    df = _serie()
    s = BollingerCassure({"sortie": "aucune"})
    t = int(np.flatnonzero(s.signals(df).entry)[0])
    trou = df.drop(df.index[t - 5])                                     # une bougie manquante dans la fenêtre
    sig = s.signals(trou)
    assert not sig.entry[t - 1]                                         # même bougie de signal, décalée d'un rang


def test_bollinger_moyenne_montante_ne_fait_que_filtrer():
    df = _serie(seed=7)
    a = BollingerCassure({"pente_n": 0}).signals(df).entry
    b = BollingerCassure({"pente_n": 5}).signals(df).entry
    assert (b <= a).all()


def test_bollinger_stop_initial_sous_le_prix_d_entree_et_jamais_baisse():
    df = _serie(1500, seed=11)
    s = BollingerCassure({"sortie": "aucune"})
    from backend.features.indicators import atr
    a = atr(df["high"].to_numpy(), df["low"].to_numpy(), df["close"].to_numpy())
    for mode in ("atr", "structure"):
        r = Regles(stop_mode=mode, sortie="securise_suiveur", rejeter_stop_franchi=True)
        for x in simuler(df, s.signals(df), r, atr_v=a, pas_ms=3_600_000):
            assert x["stop_initial"] < x["px_entree"]
            if x["raison"] == "stop":
                assert x["px_sortie"] <= max(x["px_entree"] * 2, x["px_sortie"])


# ---------------------------------------------------------------- 5. interface iPhone

FRONT = Path(__file__).resolve().parents[1] / "frontend"
APP = (FRONT / "app.js").read_text()
CSS = (FRONT / "app.css").read_text()


@pytest.mark.skipif(shutil.which("node") is None, reason="node absent")
def test_etiquettes_jamais_superposees_et_objectif_corrige():
    code = """
import { placerEtiquettes } from './courbe.js';
import { objectifPrix, scenarios } from './position.js';
const cas = [[100, 101, 102], [195, 198, 199], [5, 7], [50, 50, 50, 50, 50]];
const p = cas.map((ys) => placerEtiquettes(ys, 20, 200, 18));
const ancien = objectifPrix({ objectifs: { prix_favorable: 100.1 }, cout_aller_retour: 0.0071 });
const neuf = objectifPrix({ objectifs: { prix_favorable: 100.8, formule: 2 }, cout_aller_retour: 0.0071 });
const sc = scenarios({ qte: 1, cout: 100.25, frais: 0.0025, stop: 93.14, stopActif: true, tp: null, objectif: 100.8 });
console.log(JSON.stringify({ p, ancien, neuf, sc }));
"""
    r = json.loads(subprocess.run(["node", "--input-type=module", "-e", code], cwd=FRONT, capture_output=True,
                                  text=True, check=True).stdout)
    for ys, out in zip([[100, 101, 102], [195, 198, 199], [5, 7], [50] * 5], r["p"], strict=True):
        assert all(20 - 1e-9 <= y <= 200 + 1e-9 for y in out)
        assert all(b - a >= 18 - 1e-9 for a, b in zip(out, out[1:], strict=False))   # aucune collision
        assert out == sorted(out) and len(out) == len(ys)
    assert r["ancien"] == pytest.approx(100.1 * 1.0071)                 # ancienne formule : coût réintégré
    assert r["neuf"] == pytest.approx(100.8)                            # formule 2 : inchangée
    assert r["sc"]["def"]["pct"] < 0 and r["sc"]["fav"]["pct"] > 0


def test_intitules_et_zones_de_securite():
    assert "Meilleur scénario" not in APP and "Pire scénario" not in APP
    assert "Objectif statistique indicatif" in APP and "Perte estimée au stop" in APP
    # aucune ligne d'indicateur sans élément dans la colonne d'icône (texte vertical)
    assert '${ic || `<i aria-hidden="true"></i>`}' in APP
    assert "env(safe-area-inset-top" in CSS and "padding: var(--sat) 12px 0" in CSS
    assert CSS.count("env(safe-area-inset-") == 4                      # une seule définition par côté (:root)
    assert 'const PERIODES = ["1m", "5m", "15m", "1h", "4h", "24h", "7j", "30j", "90j", "1a", "tout"]' in \
        (FRONT.parent / "scripts" / "scenarios_courbes.cjs").read_text()

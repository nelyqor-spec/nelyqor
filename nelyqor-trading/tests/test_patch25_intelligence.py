"""PATCH 25 — intelligence des achats : gestion automatique du risque, garde bayésienne mutualisée (laboratoire),
détection précoce (laboratoire), journal des opportunités par période, latence décomposée, mode expérimental borné.

Ces tests vérifient des PROPRIÉTÉS (sens des effets, bornes, causalité, désactivation par défaut, chemin du Guardian),
jamais une rentabilité."""
from __future__ import annotations

import json
from decimal import Decimal as D

import numpy as np
import pandas as pd
import pytest

from backend.core.clock import FakeClock
from backend.core.config import HardLimits
from backend.portfolio import experimental as EX
from backend.portfolio import garde_bayes as GB
from backend.portfolio import profils as P
from backend.portfolio import risque_auto as RA
from backend.portfolio.decision import DecisionEngine, HeldPosition, rang_opportunite
from backend.runner import invariants_achat
from tests.conftest import post_command
from tests.test_maj_strategies import EveryK, state_for, trend_df
from tests.test_resilience import make_engine


def _entree(df=None, strat=None, **kw):
    df = trend_df(drift=0.006) if df is None else df
    de = DecisionEngine([strat or EveryK()], HardLimits.load(), D("0.0025"), D("0.0015"))
    st = state_for(df)
    eq = kw.pop("equity", D(100))
    return de.evaluate_entry(st.info, st, df, eq, eq, D(0), kw.pop("held", None), D(1_000_000), **kw)[0]


# ------------------------------------------------------------------ 1. gestion automatique du risque
def _ev(risque=20.0, t=8.0, seuil=4.0, esp=0.02, cout=0.006):
    return RA.Evaluation(risque=risque, t=t, seuil_t=seuil, esperance_nette=esp, cout_aller_retour=cout)


def test_risque_auto_reste_dans_l_enveloppe_prudent_equilibre():
    eq, pr = P.PROFILS["equilibre"], P.PROFILS["prudent"]
    for r in (0, 25, 50, 75, 100):
        for t in (4.0, 5.0, 8.0, 20.0):
            p = RA.profil_pour(_ev(risque=r, t=t))
            assert pr.kelly_fraction <= p.kelly_fraction <= eq.kelly_fraction
            assert eq.lambda_cvar <= p.lambda_cvar <= pr.lambda_cvar
            assert D("0.30") <= p.plafond_base <= D("0.50") and D("0.03") <= p.perte_stress_max <= D("0.05")
            assert p.incertitude_k == RA.K_MIN == 2.0


def test_risque_plus_eleve_jamais_plus_gros_et_rendement_doit_justifier_la_taille():
    bas, haut = RA.profil_pour(_ev(risque=10)), RA.profil_pour(_ev(risque=80))
    assert haut.kelly_fraction <= bas.kelly_fraction and haut.plafond_base < bas.plafond_base
    assert haut.perte_stress_max < bas.perte_stress_max and haut.lambda_cvar > bas.lambda_cvar
    # risque faible MAIS espérance minuscule : taille réduite (le rendement doit justifier l'investissement)
    assert RA.facteur_rendement(_ev(risque=5, esp=0.003, cout=0.006)) == 0.25
    assert RA.facteur_rendement(_ev(risque=5, esp=0.012, cout=0.006)) == 1.0
    assert RA.facteur_rendement(_ev(esp=-0.01)) == 0.0
    # solidité : avantage tout juste au seuil -> réglage le plus prudent
    assert RA.solidite(_ev(t=4.0, seuil=4.0)) == 0.0 and RA.solidite(_ev(t=8.0, seuil=4.0)) == 1.0


def test_moteur_automatique_n_investit_jamais_plus_que_l_ancien_profil_par_defaut(monkeypatch):
    import backend.portfolio.decision as dec
    for risque in (10.0, 40.0, 70.0):
        monkeypatch.setattr(dec, "risk_score", lambda *a, _r=risque, **k: _r)
        a = _entree(risque_auto=True)
        e = _entree(profil=P.PROFILS["equilibre"])
        assert a.details["profil"] == "automatique" and a.amount_quote <= e.amount_quote, risque
        if risque <= 40:
            assert a.action == "acheter" and a.details["risque_automatique"]["risque"] == risque
        else:   # risque élevé : montant plafonné sous le minimum protégeable -> refus, comme l'ancien profil par défaut
            assert a.action == e.action == "attendre"
    monkeypatch.setattr(dec, "risk_score", lambda *a, **k: 10.0)
    bas = _entree(risque_auto=True).amount_quote
    monkeypatch.setattr(dec, "risk_score", lambda *a, **k: 70.0)
    assert _entree(risque_auto=True).amount_quote <= bas


def test_risque_auto_n_abaisse_jamais_l_exigence_statistique():
    a = _entree(risque_auto=True, seuil_t=50.0)          # seuil corrigé très élevé : refus quel que soit le risque
    assert a.action == "attendre" and a.details["seuil_t"] == 50.0
    assert any("avantage net non démontré" in r for r in a.reasons)
    falling = _entree(df=trend_df(drift=-0.001), risque_auto=True)
    assert falling.action == "attendre"


# ------------------------------------------------------------------ 2. garde bayésienne mutualisée (laboratoire)
def _groupes(mu, n_marches=10, n=30, sd=0.03, seed=0):
    rng = np.random.default_rng(seed)
    return {f"M{i}": rng.normal(mu, sd, n) for i in range(n_marches)}


def test_garde_bayes_herite_d_un_avantage_mutualise_et_refuse_sans_avantage():
    g = _groupes(0.02)
    g["CIBLE"] = np.asarray([])                           # marché sans aucun cycle : hérite de la loi commune
    assert GB.decider(g, "CIBLE")["accepte"]
    assert not GB.decider(_groupes(0.0, seed=3) | {"CIBLE": np.asarray([])}, "CIBLE")["accepte"]
    assert not GB.decider(_groupes(-0.01) | {"CIBLE": np.asarray([])}, "CIBLE")["accepte"]
    peu = _groupes(0.05, n_marches=3)                    # moins de 5 marchés : jamais accepté
    assert not GB.decider(peu | {"CIBLE": np.asarray([])}, "CIBLE")["accepte"]
    # un marché dont les cycles propres sont mauvais n'est pas sauvé par la mutualisation
    mauvais = g | {"CIBLE": np.random.default_rng(9).normal(-0.03, 0.03, 200)}
    assert not GB.decider(mauvais, "CIBLE")["accepte"]


def test_garde_bayes_statistiques_suffisantes_identiques_et_plancher_prudent():
    g = _groupes(0.004, seed=5)
    a = GB.loi_commune(g)
    b = GB.loi_commune_stats(np.array([len(x) for x in g.values()]), np.array([x.mean() for x in g.values()]),
                             np.array([((x - x.mean()) ** 2).sum() for x in g.values()]))
    assert a is not None and b is not None
    for k in ("mu0", "var_mu0", "tau2", "sigma2"):
        assert a[k] == pytest.approx(b[k])
    assert a["tau2"] >= a["sigma2"] / 50 - 1e-15            # hétérogénéité jamais supposée nulle
    post = GB.a_posteriori(np.asarray([]), a)
    assert post["poids_marche"] == 0 and post["ecart_type"] ** 2 >= a["tau2"]


# ------------------------------------------------------------------ 3. détection précoce (laboratoire, causale)
def _df15(n=900, seed=2):
    rng = np.random.default_rng(seed)
    c = 100 * np.exp(np.cumsum(rng.normal(0.0002, 0.004, n)))
    o = np.r_[c[0], c[:-1]]
    idx = pd.Index([1_700_000_000_000 + i * 900_000 for i in range(n)], dtype="int64")
    return pd.DataFrame({"open": o, "high": np.maximum(o, c) * 1.002, "low": np.minimum(o, c) * 0.998, "close": c,
                         "volume": rng.uniform(500, 1500, n)}, index=idx)


def test_detection_precoce_causale_et_inactive_par_defaut():
    from backend.strategies import detection_precoce as DP
    assert DP.ACTIVES_PAR_DEFAUT == frozenset()
    df = _df15()
    for cls in DP.STRATEGIES_PRECOCES.values():
        s = cls()
        full = s.signals(df)
        for t in (400, 650, 899):
            part = s.signals(df.iloc[:t + 1])
            assert bool(part.entry[-1]) == bool(full.entry[t]), (s.name, t)   # aucune donnée future
            assert bool(part.exit[-1]) == bool(full.exit[t]), (s.name, t)
    from backend.core.config import load_strategy_params
    from backend.strategies.base import build_strategies
    noms = {s.name for s in build_strategies(load_strategy_params())}
    assert not noms & set(DP.STRATEGIES_PRECOCES)            # jamais branchée au moteur


# ------------------------------------------------------------------ 4. journal des opportunités manquées
def test_manquees_separe_avant_et_depuis_le_depart_et_reclasse_l_ancienne_latence():
    from backend.analyse.manquees import JournalManquees
    t0 = 1_770_000_000_000
    ancien = {"version": 1, "ouvertes": {}, "compteurs": {"latence": {"hausse réelle": 1},
                                                          "aucun_signal": {"hausse réelle": 1}}, "closes": [
        {"marche": "A-EUR", "t": t0, "prix": 1.0, "resultat": "aucun signal", "raisons": [], "latence_ms": 1500.0,
         "cause": "latence", "issue": "hausse réelle", "manquee": True, "controles": {}},
        {"marche": "B-EUR", "t": t0 + 10 * 60_000, "prix": 1.0, "resultat": "aucun signal", "raisons": [],
         "latence_ms": 20.0, "cause": "aucun_signal", "issue": "hausse réelle", "manquee": True, "controles": {}}]}
    j = JournalManquees()
    assert j.restaurer(json.loads(json.dumps(ancien)))
    r = j.resume(depart_ms=t0 + 5 * 60_000)
    a = next(e for e in r["dernieres"] if e["marche"] == "A-EUR")
    assert a["cause"] == "aucun_signal" and a["cause_avant_patch25"] == "latence" and a["latence_excessive"]
    assert r["reclassement_patch25"]
    p = r["periodes"]
    assert p["avant_depart"]["classees"] == 1 and p["depuis_depart"]["classees"] == 1
    assert j.etat()["version"] == 3   # PATCH 28 : version 3 (garde détaillée)


# ------------------------------------------------------------------ 5. latence décomposée (moteur réactif)
async def test_latence_decomposee_par_etape(tmp_path):
    from tests.test_patch23_cadence import _mouvement_de_quelques_secondes, _preparer_reactif
    eng, clock, rest, mk, base = await _preparer_reactif(tmp_path, "evenementielle")
    await _mouvement_de_quelques_secondes(eng, clock, rest, mk, base)
    eng.publier_reactivite()
    et = eng.db.kv_get("reactivite")["etapes_ms"]
    for k in ("file_attente", "attente_cycle_decision", "reception", "indicateurs", "signal_et_decision"):
        assert k in et and et[k]["n"] >= 1, k
    assert "guardian_et_execution" in et and "controles_prealables" in et   # un achat a été soumis
    assert et["reception"]["mediane"] == 40


# ------------------------------------------------------------------ 6. mode expérimental
def _ctx(mu=0.02, engage=D(0), positions=0):
    loi = GB.loi_commune(_groupes(mu, n_marches=12, n=40, sd=0.03))
    return EX.ContexteExperimental(loi_pour=lambda s, m: loi, engage=engage, positions=positions)


def test_experimental_absent_par_defaut_aucun_changement():
    rare = EveryK(k=100)                                   # ≈ 12 cycles < 20 : refus statistique
    a, b = _entree(strat=rare, risque_auto=True), _entree(strat=rare, risque_auto=True, experimental=None)
    assert a.action == b.action == "attendre" and a.reasons == b.reasons
    assert any("cycles complets passés" in r for r in a.reasons) and "experimental" not in a.details


def test_experimental_petite_position_marquee_quand_l_avantage_mutualise_est_probable():
    p = _entree(strat=EveryK(k=100), risque_auto=True, experimental=_ctx(), equity=D(500))
    assert p.action == "acheter" and p.details["methode"] == EX.METHODE
    e = p.details["experimental"]
    assert e["proba_positive"] >= 0.80 and e["esperance_posteriori"] > 0 and e["n_cycles_marche"] < 20
    assert any("cycles complets passés" in r for r in e["refus_moteur_principal"])   # refus principal conservé
    m = state_for(trend_df(drift=0.006)).info
    assert m.min_order_quote <= p.amount_quote <= D(500) * EX.REGLES.budget_fraction
    assert p.amount_quote <= 2 * max(m.min_order_quote, D(str(p.details["minimum_protegeable"]))) + D("0.01")
    assert p.details["perte_estimee_au_stop_eur"] <= p.details["budget_perte_eur"] == 5.0
    assert 0 < p.details["stop"] < p.details["prix_reference_achat"]
    assert invariants_achat(p) is None
    assert rang_opportunite(p)[0] == 0.0 < rang_opportunite(_entree(risque_auto=True))[0]
    # capital de 100 € : budget expérimental 10 € sous le minimum protégeable de ce marché -> refus, jamais d'arrondi
    petit = _entree(strat=EveryK(k=100), risque_auto=True, experimental=_ctx())
    assert petit.action == "attendre" and any("budget insuffisant" in r for r in petit.reasons)   # toujours après le principal


def test_experimental_refuse_sans_avantage_ni_budget_ni_renforcement():
    rare = EveryK(k=100)
    kw = {"risque_auto": True, "equity": D(500), "df": trend_df(drift=0.0)}   # marché sans tendance propre
    assert _entree(strat=rare, experimental=_ctx(mu=0.02), **kw).action == "acheter"    # témoin : accepté
    neg = _entree(strat=rare, experimental=_ctx(mu=-0.01), **kw)
    nul = _entree(strat=rare, experimental=_ctx(mu=0.0), **kw)
    for q in (neg, nul):
        assert q.action == "attendre" and any("probabilité d'une espérance positive" in r for r in q.reasons)
    plein = _entree(strat=rare, experimental=_ctx(positions=3), **kw)
    assert plein.action == "attendre" and any("positions expérimentales" in r for r in plein.reasons)
    epuise = _entree(strat=rare, experimental=_ctx(engage=D("45")), **kw)
    assert epuise.action == "attendre" and any("budget" in r for r in epuise.reasons)
    pos = HeldPosition("BTC-EUR", D("0.0001"), D(1), 0, "factice", D("0.5"))
    tenu = _entree(strat=rare, experimental=_ctx(), held=pos, **kw)
    assert tenu.action == "attendre" and any("renforcement" in r for r in tenu.reasons)
    # un refus NON statistique (espérance négative sur 20 cycles et plus) n'est jamais contourné
    kw["df"] = trend_df(drift=-0.001)
    baisse = _entree(experimental=_ctx(mu=0.02), **kw)
    assert baisse.action == "attendre" and "experimental" not in baisse.details


def test_experimental_montant_proportionne_a_l_incertitude():
    m80, _ = EX.montant(D(5), 0.80, D(500), D(0), 0, 0.03)
    m90, _ = EX.montant(D(5), 0.90, D(500), D(0), 0, 0.03)
    m99, _ = EX.montant(D(5), 0.99, D(500), D(0), 0, 0.03)
    assert m80 == D(5) < m90 < m99 == D(10)
    assert EX.montant(D(5), 0.99, D(500), D(48), 0, 0.03)[0] == 0          # jamais au-delà du budget (50 €)
    assert EX.montant(D(5), 0.99, D(500), D(42), 0, 0.03)[0] == D("8.00")  # réduit au reste du budget
    assert EX.montant(D(5), 0.80, D(100), D(0), 0, 0.5)[1] is not None      # perte au stop > 1 % du capital


def test_invariants_experimentaux_reverifies():
    from backend.portfolio.decision import Proposal
    p = Proposal("X-EUR", "acheter", "s", amount_quote=D(5), details={
        "methode": EX.METHODE, "experimental": {"proba_positive": 0.6, "esperance_posteriori": 0.01},
        "stop": 0.9, "prix_reference_achat": 1.0, "perte_estimee_au_stop_eur": 0.1, "budget_perte_eur": 1.0})
    assert "80 %" in invariants_achat(p)
    p.details["experimental"]["proba_positive"] = 0.9
    assert invariants_achat(p) is None
    p.details["stop"] = 1.1
    assert "stop" in invariants_achat(p)
    p.details["stop"], p.details["perte_estimee_au_stop_eur"] = 0.9, 2.0
    assert "perte au stop" in invariants_achat(p)


def test_bilan_apres_frais_rattache_les_positions_experimentales():
    t0 = 1_770_000_000_000
    journal = [{"ts": t0, "marche": "A-EUR"}, {"ts": t0 + 1000, "marche": "B-EUR"}, {"ts": t0, "marche": "C-EUR"}]
    cyc = [{"marche": "A-EUR", "ouverture_ms": t0 + 500, "cloture_ms": t0 + 9_000_000, "resultat_eur": D("-0.12"),
            "rendement": D("-0.024"), "frais_eur": D("0.03")},
           {"marche": "B-EUR", "ouverture_ms": t0 + 2000, "cloture_ms": None, "frais_eur": D("0.01")},
           {"marche": "C-EUR", "ouverture_ms": t0 - 3_600_000, "cloture_ms": t0 - 1, "resultat_eur": D(1),
            "rendement": D("0.2"), "frais_eur": D(0)}]
    b = EX.bilan(journal, cyc)
    assert (b["positions"], b["cloturees"], b["ouvertes"]) == (3, 1, 1)
    assert b["resultat_net_eur"] == -0.12 and "trop peu" in b["conclusion"]
    assert b["lignes"][2]["statut"] == "non exécutée"          # cycle ANTÉRIEUR à la décision : jamais rattaché


async def test_mode_experimental_desactive_par_defaut_et_commande_signee(tmp_path):
    clock = FakeClock(1_770_000_000_000)
    eng, db = make_engine(tmp_path, clock)
    seen = []
    eng.decider.evaluate_entry = lambda *a, **k: (seen.append(k), [])[1]  # type: ignore[method-assign]
    await eng.step()
    assert seen and all(k["experimental"] is None for k in seen) and not eng.experimental_actif()
    post_command(eng, "e1", clock.now_ms(), "set_experimental", {"actif": True})
    clock.advance(61_000)
    seen.clear()
    await eng.step()
    res = json.loads(db.one("SELECT result FROM control_commands WHERE id='e1'")["result"])
    assert res["ok"] and eng.experimental_actif()
    assert seen and all(isinstance(k["experimental"], EX.ContexteExperimental) for k in seen)
    assert db.one("SELECT COUNT(*) n FROM audit WHERE action='mode expérimental'")["n"] == 1
    assert eng._contexte_experimental("real", {}, {}, clock.now_ms(), False) is None     # jamais en réel
    post_command(eng, "e2", clock.now_ms(), "set_experimental", {"actif": "oui"})
    clock.advance(61_000)
    await eng.step()
    assert not json.loads(db.one("SELECT result FROM control_commands WHERE id='e2'")["result"])["ok"]


def test_api_mode_experimental(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from backend.api.app import create_app
    from backend.api.auth import AuthManager, hash_password
    from backend.core.config import Settings
    from backend.storage.channels import open_command_writer
    lab = tmp_path / "labo.json"
    monkeypatch.setenv("NELYQOR_LABO_FILE", str(lab))
    s = Settings(db_path=tmp_path / "e.db", role="api", secrets_dir=tmp_path, cookie_secure=True)
    open_command_writer(s.commands_file).close()
    c = TestClient(create_app(s, AuthManager(hash_password("un-mot-de-passe-solide-42"))), base_url="https://t")
    assert c.get("/api/experimental").status_code == 401
    h = {"X-CSRF-Token": c.post("/api/login", json={"password": "un-mot-de-passe-solide-42"}).json()["csrf"]}
    r = c.get("/api/experimental").json()
    assert r["actif"] is False and r["bilan"]["positions"] == 0 and r["regles"]["positions_max"] == 3
    assert c.post("/api/control/experimental", json={"actif": True}).status_code == 403            # CSRF requis
    assert c.post("/api/control/experimental", json={"actif": True}, headers=h).status_code == 422  # confirmation
    ok = {"actif": True, "confirmation": True}
    assert c.post("/api/control/experimental", json=ok, headers=h).status_code == 409   # non validé au laboratoire
    lab.write_text(json.dumps({"version": "laboratoire-1", "experimental_valide": False}))
    assert c.post("/api/control/experimental", json=ok, headers=h).status_code == 409
    lab.write_text(json.dumps({"version": "laboratoire-1", "experimental_valide": True}))
    assert c.post("/api/control/experimental", json=ok, headers=h).status_code == 200
    assert c.post("/api/control/experimental", json={"actif": False}, headers=h).status_code == 200  # arrêt libre
    cmds = [r["command"] for r in open_command_writer(s.commands_file).q("SELECT command FROM control_commands")]
    assert cmds == ["set_experimental", "set_experimental"]


def test_nombre_de_marches_websocket_reglable_defaut_inchange():
    from backend.market_data.ws_feed import FeedConfig, marches_ws
    assert FeedConfig().max_markets == 30 == marches_ws(None) == marches_ws("") == marches_ws("abc")
    assert marches_ws("60") == 60 and marches_ws("5000") == 100 and marches_ws("-3") == 1

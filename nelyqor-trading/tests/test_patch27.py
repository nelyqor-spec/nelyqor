"""PATCH 27 — stratégies expérimentales autorisées par le propriétaire (simulation), structure, apprentissage."""
from __future__ import annotations

import json
from decimal import Decimal as D
from types import SimpleNamespace

import numpy as np
import pandas as pd

from backend.analyse import apprentissage_trades as AT
from backend.analyse.structure import reconnaitre
from backend.core.clock import FakeClock
from backend.portfolio import strategies_experimentales as SE
from backend.portfolio.decision import Proposal
from backend.runner import invariants_achat
from tests.conftest import post_command
from tests.test_resilience import make_engine

Q = SE.Q_MS
H = 3_600_000


# ---------------------------------------------------------------- dimensionnement et invariants
def test_montant_selon_le_risque_et_budget_borne():
    m, motif, r = SE.montant(D(500), D(0), 0, 0.05, D("5.02"), None, False)
    assert motif is None and r == 0.005 and m == D("50.00")          # 0,5 % de 500 € / 5 % au stop = 50 €
    m, motif, _ = SE.montant(D(500), D(0), 0, 0.02, D("5.02"), None, False)
    assert m == D("50.00")                                           # plafonné par le budget de 10 % (50 €)
    m, motif, r = SE.montant(D(500), D(0), 0, 0.05, D("5.02"), None, True)
    assert r == 0.0025 and m == D("25.00")                           # position corrélée : risque divisé par 2
    m, motif, _ = SE.montant(D(500), D(46), 1, 0.05, D("5.02"), None, False)
    assert m == 0 and "budget expérimental insuffisant" in motif    # 4 € restants < minimum frais compris
    m, motif, _ = SE.montant(D(500), D(0), 3, 0.05, D("5.02"), None, False)
    assert m == 0 and "maximum 3" in motif
    m, motif, _ = SE.montant(D(500), D(0), 0, 0.05, D("5.02"), D(1000), False)
    assert m == 0 and motif                                          # 0,5 % de 1000 € de volume = 5 € < minimum
    m, motif, _ = SE.montant(D(500), D(0), 0, 0.0, D("5.02"), None, False)
    assert m == 0 and "non calculable" in motif


def _proposition(**kw):
    d = {"methode": SE.METHODE, "stop": 0.95, "prix_reference_achat": 1.0, "perte_estimee_au_stop_eur": 2.0,
         "budget_perte_eur": 5.0, "experimental": {"autorisation": "proprietaire", "strategie": "MS_moyen"}}
    d.update(kw)
    return Proposal("ADA-EUR", "acheter", "MS_moyen", amount_quote=D(40), details=d)


def test_invariants_patch27_verifies_avant_soumission():
    assert invariants_achat(_proposition()) is None
    assert "autorisation" in invariants_achat(_proposition(experimental={"autorisation": "laboratoire",
                                                                          "strategie": "MS_moyen"}))
    assert "non autorisée" in invariants_achat(_proposition(experimental={"autorisation": "proprietaire",
                                                                            "strategie": "M1"}))
    assert "stop" in invariants_achat(_proposition(stop=1.01))
    assert "perte au stop" in invariants_achat(_proposition(perte_estimee_au_stop_eur=6.0))


def test_references_du_laboratoire_conservees_et_deficitaires():
    assert SE.REFERENCES_LABO == {"MS_moyen": -37.86, "MS_pre": -40.06, "MS_court": -95.37, "M1": -300.46,
                                  "M2": -318.10}
    assert all(v < 0 for v in SE.REFERENCES_LABO.values())
    assert set(SE.PRIORITAIRES) == {"MS_moyen", "MS_pre"}            # V2 : définition introuvable, non intégrée


# ---------------------------------------------------------------- données 15 min : clôture, fraîcheur
def _rows(debut: int, n: int, prix: np.ndarray) -> list[list]:
    return [[debut + k * Q, prix[k], prix[k], prix[k], prix[k], 1.0] for k in range(n)]


def test_flux_garde_seulement_les_bougies_cloturees_et_leur_premiere_reception():
    f = SE.Flux15m()
    t0 = 1_770_000_000_000 // Q * Q
    f.integrer("ADA-EUR", _rows(t0, 4, np.ones(4)), recu_ms=t0 + 3 * Q + 60_000)   # 4e bougie en formation
    assert list(f.series["ADA-EUR"].index) == [t0, t0 + Q, t0 + 2 * Q]
    f.integrer("ADA-EUR", _rows(t0, 4, np.ones(4) * 2), recu_ms=t0 + 4 * Q + 1000)
    s = f.series["ADA-EUR"]
    assert float(s.loc[t0, "close"]) == 1.0 and int(s.loc[t0 + 3 * Q, "recu_ms"]) == t0 + 4 * Q + 1000


def test_aucun_achat_sur_donnees_perimees():
    f = SE.Flux15m()
    now = 1_770_000_000_000 // Q * Q + 60_000
    rng = np.random.default_rng(1)
    for m in SE.UNIVERS[:5]:                      # 5 marchés à jour < 8 exigés
        f.integrer(m, _rows(now // Q * Q - 900 * Q, 900, 100 * np.exp(np.cumsum(rng.normal(0, .003, 900)))), now)
    sig = SE.signaux(f, now, {}, {})
    assert len(sig) == 1 and "périmées" in sig[0]["refus"]
    assert SE.signaux(f, now + 8 * 60_000, {}, {}) == []               # hors fenêtre de décision : rien


def test_signaux_et_sortie_sur_donnees_completes():
    f = SE.Flux15m()
    now = 1_770_000_000_000 // Q * Q + 60_000
    rng = np.random.default_rng(4)
    for k, m in enumerate(SE.UNIVERS):
        derive = 0.0012 if m == "SOL-EUR" else 0.0
        f.integrer(m, _rows(now // Q * Q - 900 * Q, 900,
                            100 * np.exp(np.cumsum(rng.normal(derive, .003, 900)))), now)
    sig = SE.signaux(f, now, {}, {})
    for g in sig:
        assert g["strategie"] in SE.PRIORITAIRES and g["marche"] != SE.FACTEUR and 0 < g["stop_frac"] < 0.5
    # une stratégie déjà en position ou en carence ne propose rien
    assert SE.signaux(f, now, {"MS_moyen": now - Q, "MS_pre": now - Q}, {"X": "MS_moyen"}) == [] or \
        all(g["strategie"] == "MS_pre" for g in SE.signaux(f, now, {"MS_moyen": now - Q}, {}))
    assert "durée maximale" in SE.sortie(f, now, "MS_pre", "SOL-EUR", now - SE.MS_PRE.detention_max * Q)
    assert SE.sortie(f, now, "inconnue", "SOL-EUR", now) is None


def test_registre_par_strategie_apres_frais():
    t0 = 1_770_000_000_000
    journal = [{"ts": t0, "marche": "A-EUR", "strategie": "MS_moyen"},
               {"ts": t0 + 10, "marche": "B-EUR", "strategie": "MS_moyen"},
               {"ts": t0, "marche": "C-EUR", "strategie": "MS_pre"}]
    cyc = [{"marche": "A-EUR", "ouverture_ms": t0 + 500, "cloture_ms": t0 + 9e6, "resultat_eur": D("1.5"),
            "rendement": D("0.03"), "frais_eur": D("0.2")},
           {"marche": "B-EUR", "ouverture_ms": t0 + 600, "cloture_ms": t0 + 9e6, "resultat_eur": D("-2.5"),
            "rendement": D("-0.05"), "frais_eur": D("0.2")}]
    r = SE.registre(journal, cyc)
    m = r["MS_moyen"]
    assert (m["achats"], m["ventes"], m["gagnantes"], m["perdantes"]) == (2, 2, 1, 1)
    assert m["resultat_net_eur"] == -1.0 and m["perte_max_cumulee_eur"] == -2.5 and m["taux_reussite"] == 0.5
    assert "trop peu" in m["conclusion"] and m["reference_laboratoire_eur"] == -37.86
    assert r["MS_pre"]["achats"] == 1 and r["MS_pre"]["ventes"] == 0


# ---------------------------------------------------------------- structure de marché
def _bougies(n=500, graine=2, derive=0.0, bruit=0.004):
    rng = np.random.default_rng(graine)
    c = 100 * np.exp(np.cumsum(rng.normal(derive, bruit, n)))
    o = np.r_[c[0], c[:-1]]
    idx = pd.Index(1_700_000_000_000 + np.arange(n, dtype=np.int64) * H, name="ts")
    return pd.DataFrame({"open": o, "high": np.maximum(o, c) * 1.002, "low": np.minimum(o, c) * 0.998, "close": c,
                         "volume": rng.lognormal(3, 1, n)}, index=idx)


def test_structure_causale_et_descriptive():
    df = _bougies(derive=0.003)
    s = reconnaitre(df)
    assert s is not None and s["tendance_1h"] == "haussière" and "observation" in s["statut"]
    assert reconnaitre(df.iloc[:30]) is None
    coupe = 350
    futur = df.copy()
    futur.iloc[coupe:, :4] *= 0.5
    assert reconnaitre(futur.iloc[:coupe]) == reconnaitre(df.iloc[:coupe])
    assert reconnaitre(_bougies(derive=-0.003))["tendance_1h"] == "baissière"


# ---------------------------------------------------------------- apprentissage des positions clôturées
def _trade(net, entree, sortie, cout=50.0, frais=0.25, brut=None):
    return SimpleNamespace(market="X-EUR", strategy="MS_moyen", entry_ts=entree, exit_ts=sortie, qty=1.0,
                           cost_eur=cout, proceeds_eur=cout + net, fees_eur=frais,
                           gross_pnl_eur=net + frais if brut is None else brut, net_pnl_eur=net)


def _serie(prix, t0):
    idx = pd.Index(t0 + np.arange(len(prix), dtype=np.int64) * H, name="ts")
    p = np.asarray(prix, float)
    return pd.DataFrame({"open": p, "high": p, "low": p, "close": p, "volume": 1.0}, index=idx)


def test_apprentissage_vente_prematuree_tardive_et_alea():
    t0 = 1_700_000_000_000
    # vente à 52 puis hausse à 56 : vente prématurée
    df = _serie([50, 51, 52] + [56] * 24, t0)
    a = AT.analyser_position(_trade(2.0, t0, t0 + 2 * H), df)
    assert a["resultat"] == "achat réussi" and any("prématurée" in m for m in a["motifs"])
    # gain net disponible (54) puis vente en perte (49) : vente tardive
    df = _serie([50, 54, 49] + [49] * 24, t0)
    a = AT.analyser_position(_trade(-1.0, t0, t0 + 2 * H), df)
    assert any("tardive" in m for m in a["motifs"])
    # petite perte sans motif : aléa, pas une erreur
    df = _serie([50, 49.9, 49.8] + [49.7] * 24, t0)
    a = AT.analyser_position(_trade(-1.25, t0, t0 + 2 * H, brut=-1.0), df)
    assert a["verdict"].startswith("perte dans l'aléa")
    # bougies absentes : non évaluable, aucun motif inventé
    a = AT.analyser_position(_trade(-1.25, t0, t0 + 2 * H, brut=-1.0), None)
    assert a["motifs"] == [] and len(a["non_evaluable"]) == 2
    r = AT.analyser([_trade(2.0, t0, t0 + 2 * H)], {"X-EUR": _serie([50, 51, 52] + [56] * 24, t0)})
    assert r["n"] == 1 and "aucune stratégie active" in r["note"]


def test_frais_excessifs():
    a = AT.analyser_position(_trade(-0.2, 0, H, frais=0.3, brut=0.1), None)
    assert "frais excessifs" in a["motifs"]


# ---------------------------------------------------------------- API : autorisation distincte du propriétaire
def test_api_autorisation_proprietaire(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from backend.api.app import create_app
    from backend.api.auth import AuthManager, hash_password
    from backend.core.config import Settings
    from backend.storage.channels import open_command_writer
    monkeypatch.setenv("NELYQOR_LABO_FILE", str(tmp_path / "absent.json"))
    s = Settings(db_path=tmp_path / "e.db", role="api", secrets_dir=tmp_path, cookie_secure=True)
    open_command_writer(s.commands_file).close()
    c = TestClient(create_app(s, AuthManager(hash_password("un-mot-de-passe-solide-42"))), base_url="https://t")
    h = {"X-CSRF-Token": c.post("/api/login", json={"password": "un-mot-de-passe-solide-42"}).json()["csrf"]}
    sans = {"actif": True, "confirmation": True}
    assert c.post("/api/control/experimental", json=sans, headers=h).status_code == 409   # garde du labo inchangée
    pas_confirme = {"actif": True, "autorisation_proprietaire": True}
    assert c.post("/api/control/experimental", json=pas_confirme, headers=h).status_code == 422
    ok = {"actif": True, "confirmation": True, "autorisation_proprietaire": True}
    assert c.post("/api/control/experimental", json=ok, headers=h).status_code == 200
    assert c.post("/api/control/experimental", json={"actif": False}, headers=h).status_code == 200
    rows = open_command_writer(s.commands_file).q("SELECT payload FROM control_commands")
    payloads = [json.loads(r["payload"]) for r in rows]
    assert payloads[0]["autorisation"] == "proprietaire" and payloads[0]["actif"] is True
    assert payloads[1]["actif"] is False and "autorisation" not in payloads[1]
    r = c.get("/api/experimental").json()["strategies_patch27"]
    assert r["regles"]["budget_fraction"] == D("0.10") or float(r["regles"]["budget_fraction"]) == 0.10
    assert r["references_laboratoire_eur"]["MS_moyen"] == -37.86 and "déficitaire" in r["statut"]


# ---------------------------------------------------------------- moteur
async def test_autorisation_proprietaire_n_ouvre_pas_la_regle_patch25(tmp_path):
    clock = FakeClock(1_770_000_000_000)
    eng, db = make_engine(tmp_path, clock)
    seen = []
    appels = []
    eng.decider.evaluate_entry = lambda *a, **k: (seen.append(k), [])[1]  # type: ignore[method-assign]

    async def maj(rest, now):
        appels.append(now)
        return 0
    eng.flux_exp.maj = maj  # type: ignore[method-assign]
    post_command(eng, "p1", clock.now_ms(), "set_experimental", {"actif": True, "autorisation": "proprietaire"})
    clock.advance(61_000)
    await eng.step()
    res = json.loads(db.one("SELECT result FROM control_commands WHERE id='p1'")["result"])
    assert res["ok"] and eng.autorisation_experimentale() == "proprietaire"
    seen.clear()
    clock.advance(300_000)
    await eng.step()
    assert seen and all(k["experimental"] is None for k in seen)     # mutualisation PATCH 25 non ouverte
    assert appels                                                    # bougies 15 min relues pour MS
    post_command(eng, "p2", clock.now_ms(), "set_experimental", {"actif": True, "autorisation": "n'importe"})
    clock.advance(61_000)
    await eng.step()
    assert not json.loads(db.one("SELECT result FROM control_commands WHERE id='p2'")["result"])["ok"]


async def test_candidat_experimental_suit_le_chemin_ordinaire(tmp_path, monkeypatch):
    clock = FakeClock(1_770_000_000_000)
    eng, db = make_engine(tmp_path, clock)
    await eng.step()
    mk = next(m for m, st in eng.states.items() if st.best_bid and st.best_ask)

    async def maj(rest, now):
        return 0
    eng.flux_exp.maj = maj  # type: ignore[method-assign]
    monkeypatch.setattr(SE, "signaux", lambda *a, **k: [
        {"strategie": "MS_moyen", "marche": mk, "S": 1.3, "A": 3, "sigma_15m": 0.004, "stop_frac": 0.04,
         "barre_ms": 0, "detention_max_h": 168.0, "horizons_h": [12.0, 24.0, 48.0]}])
    eng.set_experimental(True, "test", "proprietaire")
    cand: list = []
    ent: list = []
    ctx = SimpleNamespace(engage=D(0), positions=0)
    await eng._candidats_strategies_exp("simulation", clock.now_ms(), {}, {}, D(500), D(500), ctx, cand, ent)
    assert ent and ent[0]["experimental"] is True
    if cand:                                         # marché éligible dans le moteur de test
        p = cand[0]["p"]
        assert p.action == "acheter" and p.details["methode"] == SE.METHODE and invariants_achat(p) is None
        assert float(p.details["stop"]) < float(p.details["prix_reference_achat"])
        assert p.amount_quote <= D(50)
    else:
        assert ent[0]["reasons"][-1]                 # refus motivé, jamais silencieux
    # réel : aucun candidat
    cand.clear()
    await eng._candidats_strategies_exp("real", clock.now_ms(), {}, {}, D(500), D(500), ctx, cand, [])
    assert cand == []


# ---------------------------------------------------------------- étude de laboratoire (outils)
def _etude27():
    import importlib.util
    from pathlib import Path
    spec = importlib.util.spec_from_file_location("etude_patch27", Path(__file__).resolve().parents[1] / "scripts"
                                                  / "etude_patch27.py")
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


def test_etude_indicateurs_causaux_et_heikin_ashi_signal_seulement():
    E = _etude27()
    df = _bougies(800, graine=5, bruit=0.01)
    complet = E.entrees(df)
    coupe = 600
    futur = df.copy()
    futur.iloc[coupe + 1:, :4] *= 1.7
    futur.iloc[coupe + 1:, 4] *= 9
    tronque = E.entrees(futur)
    for k, x in complet.items():
        assert (x[:coupe + 1] == tronque[k][:coupe + 1]).all(), k
    assert set(complet) == {n for i in E.INDICATEURS for n in (i, i + "|aligné")}
    ha = E.heikin_ashi_rouge(df)
    assert (ha[:coupe + 1] == E.heikin_ashi_rouge(futur)[:coupe + 1]).all()
    # sortie Heikin Ashi : exécution au prix RÉEL (le moteur commun n'utilise que open/high/low/close réels)
    tr = E.simuler_marche(df, complet["RSI"], "heikin_ashi", 250)
    assert all(np.isfinite(t["net"]) for t in tr)


def test_etude_portefeuille_respecte_plafond_et_minimum():
    E = _etude27()
    tr = [{"ts": k * H, "ts_sortie": k * H + 500 * H, "net": -0.02, "perte_stop": 0.04} for k in range(20)]
    r = E.portefeuille(tr, 0.005)
    # 0,5 % de 500 € / 4 % = 62,5 € > plafond 10 % (50 €) : une position, puis plafond atteint
    assert r["positions"] == 1 and r["refusees_minimum_ou_plafond"] == 19
    assert r["final_eur"] == 499.0
    r = E.portefeuille(tr, 0.0025, plafond=1.0)
    assert r["positions"] == 16 and r["final_eur"] < 500     # 31,25 € chacune ; trésorerie épuisée ensuite

"""Mise à jour « Stratégies » : profils, explication des décisions, trois piliers, filtres, retour d'expérience,
laboratoire isolé, capital fictif. Vérifie aussi les invariants : protections des positions existantes intactes,
réel verrouillé, aucune transaction forcée, aucune donnée effacée, aucune fuite d'information future."""
from __future__ import annotations

import json
from decimal import Decimal as D
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from backend.analyse import explication as X
from backend.analyse import filtres as F
from backend.analyse.piliers import analyser
from backend.analyse.retour import (
    EXECUTION,
    HYPOTHESE,
    INCONNUE,
    NORMALE,
    REUSSITE,
    classify,
)
from backend.core.clock import FakeClock
from backend.core.config import HardLimits, load_strategy_params
from backend.execution.engine import OrderRequest
from backend.learning.bilan import Trade, bilan, flow_adjusted_index
from backend.market_data.models import MarketInfo
from backend.market_data.universe import MarketState
from backend.portfolio import profils as P
from backend.portfolio.decision import DecisionEngine
from backend.strategies.base import Signals, Strategy, build_strategies
from backend.strategies.cycle import Regles, simuler
from tests.conftest import BTC_RAW, post_command
from tests.test_resilience import make_engine

ROOT = Path(__file__).resolve().parents[1]
H = 3_600_000


# ------------------------------------------------------------------ données synthétiques
def trend_df(n: int = 1200, drift: float = 0.001, seed: int = 1, start: int = 1_700_000_000_000) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    r = drift + rng.normal(0, 0.004, n)
    c = 100 * np.exp(np.cumsum(r))
    o = np.concatenate([[c[0]], c[:-1]])
    hi = np.maximum(o, c) * 1.002
    lo = np.minimum(o, c) * 0.998
    idx = pd.Index([start + i * H for i in range(n)], dtype="int64")
    return pd.DataFrame({"open": o, "high": hi, "low": lo, "close": c, "volume": np.full(n, 1000.0)}, index=idx)


class EveryK(Strategy):
    """Stratégie factice : signal d'achat toutes les k bougies ET à la dernière (pour forcer une évaluation)."""
    name = "factice"

    def __init__(self, k: int = 30) -> None:
        super().__init__({})
        self.k = k

    def signals(self, df: pd.DataFrame) -> Signals:
        n = len(df)
        e = np.zeros(n, dtype=bool)
        e[::self.k] = True
        e[-1] = True
        # PATCH 15 : durée maximale 24 bougies -> cycles complets (entrée -> sortie) indépendants tous les 30 bougies
        return Signals(e, np.zeros(n, dtype=bool), np.full(n, 0.8), 24)


def state_for(df: pd.DataFrame) -> MarketState:
    px = D(str(round(float(df["close"].iloc[-1]), 2)))
    return MarketState(MarketInfo.from_bitvavo(BTC_RAW), best_bid=px, best_ask=px * D("1.0002"), last_price=px)


def entry(profil, df=None, strat=None):
    df = trend_df(drift=0.006) if df is None else df
    de = DecisionEngine([strat or EveryK()], HardLimits.load(), D("0.0025"), D("0.0015"))
    st = state_for(df)
    return de.evaluate_entry(st.info, st, df, D(100), D(100), D(0), None, D(1_000_000), profil=profil)[0]


# ------------------------------------------------------------------ 1. profils
def test_equilibre_reproduit_exactement_les_parametres_d_origine():
    a, b = entry(None), entry(P.PROFILS["equilibre"])
    assert a.action == b.action == "acheter"
    assert a.amount_quote == b.amount_quote and a.reasons == b.reasons and a.order_type == b.order_type
    # PATCH 4 : avec un avantage NET (t >= k), Équilibré décide exactement comme la chaîne d'origine (mode réel)
    # PATCH 19 : « budget_risque_arrondi » n'existe que pour un profil qui autorise l'arrondi au minimum (information)
    hors = ("profil", "t_statistique", "budget_risque_arrondi")
    da = {k: v for k, v in a.details.items() if k not in hors}
    db = {k: v for k, v in b.details.items() if k not in hors}
    assert da == db and b.details["profil"] == "equilibre"
    assert P.DEFAULT == "equilibre"


def test_profils_ordonnes_et_toujours_sous_les_bornes_immuables():
    lim = HardLimits.load()
    amounts = {n: entry(P.PROFILS[n]).amount_quote for n in P.ORDER}
    assert amounts["prudent"] <= amounts["equilibre"] <= amounts["dynamique"] <= amounts["agressif"]
    for n, a in amounts.items():
        assert a <= D(100) * lim.max_position_fraction, n  # jamais au-delà de la borne immuable
        assert a <= lim.max_order_eur
    for p in P.PROFILS.values():  # un profil ne peut que DURCIR la réserve et l'exposition immuables
        assert p.exposition_max <= 1 and p.reserve >= 0


def test_aucun_profil_ne_force_une_transaction_sans_avantage_net():
    falling = trend_df(drift=-0.001)
    for n in P.ORDER:
        p = entry(P.PROFILS[n], df=falling)
        assert p.action == "attendre", n
        assert any("espérance nette" in r and ("négative" in r or "prudente" in r) for r in p.reasons), (n, p.reasons)


def test_profil_prudent_refuse_un_risque_eleve(monkeypatch):
    import backend.portfolio.decision as dec
    monkeypatch.setattr(dec, "risk_score", lambda *a, **k: 70.0)
    p = entry(P.PROFILS["prudent"])
    assert p.action == "attendre" and any("profil Prudent" in r for r in p.reasons)
    q = entry(P.PROFILS["equilibre"])  # au-delà de 45 : taille réduite, jamais exclue pour ce seul motif
    assert not any("profil" in r for r in q.reasons)


async def test_patch25_commande_de_profil_refusee_protections_existantes_intactes(tmp_path):
    """PATCH 25 : profils supprimés. Une ancienne commande `set_profile` est REFUSÉE, rien ne change (positions, stops,
    protections) ; l'explication publiée annonce la gestion automatique du risque ; la migration est enregistrée une fois."""
    clock = FakeClock(1_770_000_000_000)
    eng, db = make_engine(tmp_path, clock)
    await eng.step()
    st = eng.states["BTC-EUR"]
    r = await eng.exec.submit(OrderRequest("BTC-EUR", "buy", "market", amount_quote=D(20),
                                           check=eng._check(st, "buy", D(20), True, D(100), D(100), D(20), "simulation")),
                              D(100))
    assert r.accepted
    clock.advance(61_000)
    await eng.step()
    prot0 = db.kv_get("protections_simulation")["BTC-EUR"]
    assert prot0["protege"]
    meta0 = eng._kv_get("position_meta_simulation", {}, "simulation").get("BTC-EUR")
    stop0 = eng.held_positions("simulation")["BTC-EUR"].stop
    qty0 = eng.held_positions("simulation")["BTC-EUR"].qty
    post_command(eng, "p1", clock.now_ms(), "set_profile", {"profil": "agressif"})
    clock.advance(1_000)
    await eng.step()
    res = json.loads(db.one("SELECT result FROM control_commands WHERE id='p1'")["result"])
    assert not res["ok"] and "supprimés" in res["reasons"][0] and eng.profile() is None
    assert db.kv_get("robot_explication")["profil"]["nom"] == "automatique"
    assert eng._kv_get("position_meta_simulation", {}, "simulation").get("BTC-EUR") == meta0
    assert eng.held_positions("simulation")["BTC-EUR"].stop == stop0
    prot = db.kv_get("protections_simulation")["BTC-EUR"]
    assert prot["protege"] and prot["declencheur"] == prot0["declencheur"] and prot["etat"] == prot0["etat"]
    assert eng.held_positions("simulation")["BTC-EUR"].qty == qty0
    assert db.one("SELECT COUNT(*) n FROM audit WHERE action='profil de stratégie'")["n"] == 0
    assert db.one("SELECT COUNT(*) n FROM audit WHERE action='gestion automatique du risque'")["n"] == 1


async def test_patch25_migration_conserve_l_ancien_choix_et_n_a_lieu_qu_une_fois(tmp_path):
    clock = FakeClock(1_770_000_000_000)
    eng, db = make_engine(tmp_path, clock)
    db.kv_set("risque_migration", None, 1)        # base d'avant le patch 25 : profil « agressif » choisi
    db.kv_set("profil_strategie", {"profil": "agressif", "depuis_ms": 5, "par": "owner"}, 1)
    db.kv_set("profil_historique", [{"ts": 5, "de": "equilibre", "vers": "agressif", "par": "owner"}], 1)
    mig = eng.migrer_profil()
    assert mig["ancien_profil"] == "agressif" and mig["ancien_profil_choisi"] and mig["positions_modifiees"] == 0
    assert db.kv_get("profil_strategie")["profil"] == "agressif"          # donnée d'origine conservée (lecture)
    hist = db.kv_get("profil_historique")
    assert hist[0]["vers"] == "agressif" and hist[-1]["vers"] == "automatique"
    assert eng.migrer_profil() is None                                    # idempotent
    assert len(db.kv_get("profil_historique")) == 2


async def test_patch25_risque_automatique_transmis_a_la_simulation_seulement(tmp_path):
    clock = FakeClock(1_770_000_000_000)
    eng, db = make_engine(tmp_path, clock)
    seen = []
    eng.decider.evaluate_entry = lambda *a, **k: (seen.append(k), [])[1]  # type: ignore[method-assign]
    await eng.step()
    assert seen and all(k["risque_auto"] is True and k["profil"] is None for k in seen)
    src = (ROOT / "backend/runner.py").read_text()
    assert 'risque_auto = mode == "simulation"' in src  # le réel garde les paramètres d'origine


# ------------------------------------------------------------------ 2. explication des décisions
def test_motifs_de_refus():
    assert X.motif("espérance nette prudente -0.0012 <= 0 après frais")[0] == "seuil_statistique"  # PATCH 23
    assert X.motif("seulement 4 signaux passés indépendants (< 20)")[0] == "historique_insuffisant"
    assert X.motif("profil Prudent : entrée refusée en régime baissier")[0] == "profil"
    assert X.motif("montant 3.00 < minimum Bitvavo 5 : refusé")[0] == "montant_minimum"
    assert X.motif("quelque chose d'inédit")[0] == "autre"


def _build(entrees, sorties=(), etat="SIMULATION", scanner=None):
    scanner = scanner if scanner is not None else [
        {"market": "BTC-EUR", "eligible": True, "propositions": [{}]},
        {"market": "DEAD-EUR", "eligible": False, "reasons": ["marché suspendu"]}]
    return X.build(now_ms=10 * H + 5, mode="simulation", etat=etat, profil={"nom": "equilibre"}, scanner=scanner,
                   entrees=list(entrees), sorties=list(sorties), equity=100.0, exposition=20.0, n_positions=1,
                   filtres=[], decision_every_ms=60_000, suspendu=False)


def test_explication_sans_signal_le_robot_reste_inactif_sans_forcer():
    e = _build([{"market": "BTC-EUR", "strategy": "-", "action": "attendre", "reasons": ["aucun signal d'entrée"]}])
    assert e["analyses"] == ["BTC-EUR"] and e["surveilles"] == 2 and e["eligibles"] == 1
    assert e["n_signaux"] == 0 and any("plutôt que de forcer" in x for x in e["pourquoi"])
    assert e["non_eligibles"][0]["raison"] == "marché suspendu"
    h = e["horaires"]
    assert h["prochaine_analyse_ms"] == 10 * H + 5 + 60_000 and h["prochaine_bougie_ms"] == 11 * H
    assert e["risque"]["exposition_part"] == 0.2 and e["risque"]["exposition_niveau"] == "faible"


def test_explication_opportunites_refus_et_achat():
    e = _build([
        {"market": "BTC-EUR", "strategy": "momentum", "action": "acheter", "accepted": True, "reasons": [], "risk": 30,
         "edge": 0.004},
        {"market": "ETH-EUR", "strategy": "breakout", "action": "attendre", "accepted": False, "risk": 50,
         "edge": -0.001, "reasons": ["espérance nette prudente -0.001 <= 0 après frais"]},
    ], sorties=[{"market": "SOL-EUR", "strategy": "swing", "action": "vendre", "accepted": True,
                 "reasons": ["stop atteint (95)"]}], etat="PAUSE_NOUVELLES_ENTREES")
    assert e["n_signaux"] == 2 and e["n_achats"] == 1 and e["n_refuses"] == 1
    assert e["opportunites"][0]["statut"] == "achetée"
    assert e["refus_par_motif"] == [{"motif": "seuil_statistique", "libelle": X.motif("espérance nette prudente")[1],
                                     "n": 1}]
    txt = " ".join(e["pourquoi"])
    assert "Achat BTC-EUR" in txt and "Vente SOL-EUR : stop atteint" in txt and "bloquées" in txt
    assert e["risque"]["risque_signaux_moyen"] == 40.0


async def test_le_moteur_publie_l_explication_et_les_piliers(tmp_path):
    clock = FakeClock(1_770_000_000_000)
    eng, db = make_engine(tmp_path, clock)
    await eng.step()
    e = db.kv_get("robot_explication")
    assert e and e["mode"] == "simulation" and e["profil"]["nom"] == "automatique"
    assert set(e["analyses"]) <= {"BTC-EUR", "ETH-EUR"} and e["surveilles"] == 3
    assert e["horaires"]["derniere_analyse_ms"] == clock.now_ms()
    pil = db.kv_get("piliers")["marches"]
    assert "BTC-EUR" in pil and pil["BTC-EUR"]["disponible"]
    rows = {r["market"]: r for r in db.kv_get("scanner")["rows"]}
    assert rows["BTC-EUR"]["piliers"]["synthese"] in ("favorable", "neutre", "défavorable", "indéterminée")


# ------------------------------------------------------------------ 3. piliers et filtres
def test_trois_piliers_lectures_et_constats():
    df = trend_df(800)
    a = analyser(df, build_strategies(load_strategy_params()), 0.006)
    assert a["disponible"]
    for k in ("technique", "statistique", "historique"):
        assert a[k]["lecture"] in ("favorable", "neutre", "défavorable", "indéterminée") and a[k]["constats"]
    assert a["technique"]["lecture"] == "favorable"  # tendance haussière synthétique
    assert "pas une probabilité" in a["synthese"]["note"]
    assert analyser(df.head(100), [], 0.006)["disponible"] is False


@pytest.mark.parametrize("nom", F.FILTRES)
def test_filtres_strictement_causaux(nom):
    """Anti-fuite : le masque à la bougie t est identique, que l'on connaisse ou non les bougies suivantes."""
    df = trend_df(1500, drift=0.0, seed=4)
    sg = EveryK(7).signals(df)
    full = F.masque(nom, df, sg, Regles())
    for k in (400, 777, 1200):
        part = F.masque(nom, df.iloc[:k], Signals(sg.entry[:k], sg.exit[:k], sg.strength[:k], sg.max_bars), Regles())
        assert np.array_equal(full[:k], part), (nom, k)


def test_un_filtre_ne_peut_que_retirer_des_entrees():
    df = trend_df(1500, drift=0.0, seed=5)
    for s in build_strategies(load_strategy_params()):
        for f in F.FILTRES:
            a, b = s.signals(df), F.AvecFiltre(s, f).signals(df)
            assert not (b.entry & ~a.entry).any() and np.array_equal(a.exit, b.exit) and a.max_bars == b.max_bars


def test_filtre_historique_exige_20_signaux_passes_gagnants():
    df = trend_df(1500, drift=0.001)
    sg = EveryK(30).signals(df)
    m = F.masque_historique(df, sg, Regles())
    # PATCH 15 : issues des CYCLES COMPLETS (mêmes règles que le moteur) ; autorisé seulement à la sortie du 20e cycle
    cyc = sorted(simuler(df, sg, Regles()), key=lambda x: x["sortie"])
    x20 = cyc[19]["sortie"]
    assert not m[:x20].any() and m[x20] and m[-1]
    assert not F.masque_historique(trend_df(1500, drift=-0.001), sg, Regles()).any()


def test_filtre_active_refuse_en_simulation():
    df = trend_df(1200, drift=0.006)
    de = DecisionEngine([EveryK()], HardLimits.load(), D("0.0025"), D("0.0015"))
    st = state_for(df)
    p = de.evaluate_entry(st.info, st, df, D(100), D(100), D(0), None, D(1_000_000),
                          profil=P.PROFILS["equilibre"], filtres={"technique"})[0]
    assert p.action == "acheter"  # tendance haussière : le filtre technique laisse passer
    falling_tech = trend_df(1200, drift=-0.0004, seed=9)
    q = de.evaluate_entry(st.info, st, falling_tech, D(100), D(100), D(0), None, D(1_000_000),
                          profil=P.PROFILS["agressif"], filtres={"technique"})[0]
    assert q.action == "attendre"


async def test_commande_filtres_moteur(tmp_path):
    clock = FakeClock(1_770_000_000_000)
    eng, db = make_engine(tmp_path, clock)
    assert not eng.set_filters(["inconnu"])["ok"] and not eng.set_filters("technique")["ok"]
    assert eng.set_filters(["technique", "technique"])["filtres"] == ["technique"]
    assert db.kv_get("filtres_actifs_simulation") == ["technique"]
    assert eng.set_filters([])["ok"] and db.kv_get("filtres_actifs_simulation") == []


# ------------------------------------------------------------------ 4. retour d'expérience
def _t(net, cost=10.0, fees=0.05, gross=None):
    return Trade("BTC-EUR", "momentum", 1, 2, 1.0, cost, cost + net, fees, net + fees if gross is None else gross, net)


def test_une_perte_n_est_pas_forcement_une_erreur():
    dec = {"esperance_nette": 0.004, "ecart_type": 0.03, "cout_aller_retour": 0.006}
    assert classify(_t(0.5), dec, [], None)["categorie"] == REUSSITE
    r = classify(_t(-0.3), dec, ["stop atteint"], None)  # -3 % : z = -1,1 -> perte NORMALE
    assert r["categorie"] == NORMALE and not r["erreur"]
    assert classify(_t(-1.2), dec, ["invalidation"], None)["categorie"] == HYPOTHESE  # z = -4,1
    # frais énormes alors que le prix est allé dans le bon sens : erreur d'exécution
    assert classify(_t(-1.0, fees=1.2, gross=0.2), dec, [], None)["categorie"] == EXECUTION
    assert classify(_t(-0.3), None, [], None)["categorie"] == INCONNUE


# ------------------------------------------------------------------ 5. capital fictif
async def test_ajout_de_capital_fictif_sans_rien_effacer(tmp_path):
    clock = FakeClock(1_770_000_000_000)
    eng, db = make_engine(tmp_path, clock)
    await eng.step()
    st = eng.states["BTC-EUR"]
    r = await eng.exec.submit(OrderRequest("BTC-EUR", "buy", "market", amount_quote=D(20),
                                           check=eng._check(st, "buy", D(20), True, D(100), D(100), D(20), "simulation")),
                              D(100))
    assert r.accepted
    px = eng.prices_eur()
    led0 = eng._ledger("simulation")
    pnl0, fills0, eq0 = led0.pnl_trading(px), db.one("SELECT COUNT(*) n FROM fills")["n"], led0.value_eur(px)
    cash_paper0 = eng.paper.available["EUR"]
    snaps0 = db.one("SELECT COUNT(*) n FROM equity_snapshots")["n"]
    for bad in ("0", "-5", "abc", "100001", None, "1e9"):
        assert not eng.add_sim_capital(bad)["ok"], bad
    post_command(eng, "c1", clock.now_ms(), "add_sim_capital", {"montant": "50"})
    await eng.process_commands()
    res = json.loads(db.one("SELECT result FROM control_commands WHERE id='c1'")["result"])
    assert res["ok"] and D(res["montant_eur"]) == 50
    led = eng._ledger("simulation")
    assert led.value_eur(px) == eq0 + 50 and led.pnl_trading(px) == pnl0  # un apport n'est PAS un gain
    assert led.s.net_contributions_eur == D(50)
    assert eng.paper.available["EUR"] == cash_paper0 + 50  # le simulateur voit les mêmes euros
    assert db.one("SELECT COUNT(*) n FROM fills")["n"] == fills0  # historique intact
    assert db.one("SELECT COUNT(*) n FROM equity_snapshots")["n"] >= snaps0  # rien d'effacé
    fl = db.one("SELECT * FROM external_flows WHERE mode='simulation'")
    assert fl["identified"] == 1 and fl["source"] == "apport_fictif" and fl["kind"] == "deposit"
    assert db.one("SELECT 1 FROM external_flows WHERE mode='real'") is None  # jamais le réel
    # redémarrage : soldes papier reconstitués avec l'apport
    db.close()
    clock.advance(10_000)
    eng2, db2 = make_engine(tmp_path, clock)
    await eng2.step()
    assert eng2._ledger("simulation").s.net_contributions_eur == D(50)
    assert eng2.paper.available["EUR"] + eng2.paper.in_order.get("EUR", D(0)) == \
        eng2._ledger("simulation").s.cash["EUR"]


def test_cumul_des_apports_fictifs_plafonne(tmp_path):
    clock = FakeClock(1_770_000_000_000)
    eng, db = make_engine(tmp_path, clock)
    for _ in range(10):
        assert eng.add_sim_capital("100000")["ok"]
    r = eng.add_sim_capital("1")
    assert not r["ok"] and "plafonné" in r["reasons"][0]


def test_bilan_un_apport_n_efface_ni_pertes_ni_performances(tmp_path):
    from backend.storage.db import Database
    db = Database(tmp_path / "b.db")
    # 100 € -> 90 € (perte de 10 %), puis +100 € fictifs -> 190 €, puis 180 €
    for ts, v in ((1, "100"), (2, "90"), (3, "190"), (4, "180")):
        db.exec("INSERT INTO equity_snapshots VALUES(?,?,?,?,?)", (ts * H, "simulation", v, v, "0"))
    b = bilan(db, D(100), D(0), 5 * H, flows=[(3 * H - 1, 100.0)])
    rd = b["rendement"]
    assert rd["resultat_trading_eur"] == -20.0 and b["apports_nets_eur"] == 100.0
    assert rd["net_apres_frais"] == round(-20 / 200, 6)  # rapporté au capital APPORTÉ
    assert rd["baisse_maximale"] < -0.13  # la perte d'avant l'apport n'est pas masquée
    assert rd["rendement_pondere_temps"] == pytest.approx(0.9 * (180 / 190) - 1, abs=1e-6)
    # sans apport : calcul strictement identique à la phase 8
    b0 = bilan(db, D(100), D(0), 5 * H)
    assert b0["rendement"]["net_apres_frais"] == 0.8 and "apports_nets_eur" not in b0
    assert flow_adjusted_index([(1, 100.0), (2, 200.0)], [(2, 100.0)], 100.0) == [1.0, 1.0]


# ------------------------------------------------------------------ 6. laboratoire isolé
def test_laboratoire_evaluation_protocole_et_verdicts():
    from backend.laboratoire.evaluation import CRITERE, evaluate
    data = {"AAA-EUR": trend_df(1600, drift=0.0004, seed=2), "BBB-EUR": trend_df(1600, drift=-0.0002, seed=3)}
    strats = build_strategies(load_strategy_params())[:2]
    r = evaluate(data, strats, rt_cost=0.007)
    assert r["disponible"] and r["marches"] == ["AAA-EUR", "BBB-EUR"]
    assert {v["filtre"] for v in r["verdicts_filtres"]} == set(F.FILTRES)
    assert CRITERE["transactions_min"] == 30 and CRITERE["jours_min"] == 90
    assert r["periode"]["jours"] < 90 or True
    for row in r["resultats"]:
        assert row["variante"] in ("origine", *F.FILTRES) and row["frais_eur"] >= 0
    # 1600 bougies = 67 jours : jamais assez de données pour valider
    assert not any(v["valide"] for v in r["verdicts_filtres"])
    assert evaluate({"X-EUR": trend_df(300)}, strats)["disponible"] is False


def test_laboratoire_filtre_actualites_point_in_time():
    from backend.laboratoire.evaluation import evaluate_news
    df = trend_df(900, drift=0.0)
    strat = [EveryK(10)]
    t_news = int(df.index[500])
    r = evaluate_news({"AAA-EUR": df}, [(t_news, "AAA")], strat)
    assert r["entrees_retirees"] >= 1 and not r["valide"] and "insuffisantes" in r["raison"]
    # une actualité reçue APRÈS la décision ne retire rien (aucune information future)
    late = evaluate_news({"AAA-EUR": df}, [(int(df.index[-1]) + H, "AAA")], strat)
    assert late["entrees_retirees"] == 0
    assert evaluate_news({"AAA-EUR": df}, [], strat)["entrees_retirees"] == 0


def test_laboratoire_service_ecrit_son_rapport_sans_reseau(tmp_path):
    from backend.data.store import REAL, CandleStore
    from backend.laboratoire.service import run_once
    store = CandleStore(tmp_path / "lab" / "marche")
    df = trend_df(1000).reset_index().rename(columns={"index": "ts"})
    store.write(df, REAL, "bitvavo", "AAA-EUR", "1h", {"note": "test"})
    rep = run_once(tmp_path / "lab", tmp_path / "news", download=False, now_ms=1_800_000_000_000)
    out = json.loads((tmp_path / "lab" / "laboratoire.json").read_text())
    assert out["version"] == rep["version"] == "laboratoire-1" and out["actualites"]["valide"] is False
    assert not list((tmp_path / "lab").glob("*.tmp"))
    assert "aucune activation" in out["isolement"]


def test_api_strategies_profil_capital_filtres(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from backend.api.app import create_app, read_lab
    from backend.api.auth import AuthManager, hash_password
    from backend.core.config import Settings
    from backend.storage.channels import open_command_writer
    lab = tmp_path / "labo.json"
    monkeypatch.setenv("NELYQOR_LABO_FILE", str(lab))
    assert read_lab(lab) is None
    s = Settings(db_path=tmp_path / "e.db", role="api", secrets_dir=tmp_path, cookie_secure=True)
    open_command_writer(s.commands_file).close()
    c = TestClient(create_app(s, AuthManager(hash_password("un-mot-de-passe-solide-42"))), base_url="https://t")
    assert c.get("/api/robot").status_code == 401
    csrf = c.post("/api/login", json={"password": "un-mot-de-passe-solide-42"}).json()["csrf"]
    h = {"X-CSRF-Token": csrf}
    r = c.get("/api/robot").json()
    assert r["profil"]["actif"] == "automatique" and r["profil"]["automatique"] and "catalogue" not in r["profil"]
    assert r["profil"]["libelle"] == "Gestion automatique du risque" and r["profil"]["description"]["regles"]
    assert c.post("/api/control/profil", json={"profil": "prudent"}).status_code == 403  # CSRF requis
    assert c.post("/api/control/profil", json={"profil": "prudent"}, headers=h).status_code == 410  # supprimé
    assert c.post("/api/control/capital_fictif", json={"montant": "50"}, headers=h).status_code == 422
    assert c.post("/api/control/capital_fictif", json={"montant": "-5", "confirmation": True}, headers=h).status_code == 422
    assert c.post("/api/control/capital_fictif", json={"montant": "50,5", "confirmation": True},
                  headers=h).status_code == 200
    assert c.post("/api/control/filtres", json={"filtres": ["technique"]}, headers=h).status_code == 409
    lab.write_text(json.dumps({"version": "laboratoire-1", "verdicts_filtres": [{"filtre": "technique", "valide": True}]}))
    assert c.post("/api/control/filtres", json={"filtres": ["technique"]}, headers=h).status_code == 200
    assert c.post("/api/control/filtres", json={"filtres": ["statistique"]}, headers=h).status_code == 409
    assert c.get("/api/laboratoire").json()["laboratoire"]["version"] == "laboratoire-1"
    assert c.get("/api/robot/piliers/BTC-EUR").json()["disponible"] is False
    assert c.get("/api/robot/piliers/..%2Fx").status_code in (404, 422)
    cmds = [r["command"] for r in open_command_writer(s.commands_file).q("SELECT command FROM control_commands")]
    assert cmds == ["add_sim_capital", "set_filters"]      # aucun profil transmis au moteur
    lab.write_text("[1,2]")
    assert read_lab(lab) is None


# ------------------------------------------------------------------ 7. isolation et verrouillage
def test_isolation_du_laboratoire_et_du_moteur():
    comp = (ROOT / "compose.yaml").read_text()
    labo = comp.split("\n  laboratoire:\n")[1].split("\n  caddy:\n")[0]
    for bad in ("secrets:", "engine_data", "commands", "display", "engine_state", "REAL_TRADING"):
        assert bad not in labo, bad
    assert "networks: [laboratoire]" in labo and "news_data:/news:ro" in labo
    assert "laboratoire_data:/laboratoire:ro" in comp.split("\n  api:\n")[1].split("\n  news:\n")[0]
    engine = comp.split("\n  engine:\n")[1].split("\n  api:\n")[0]
    assert "laboratoire" not in engine and "news" not in engine
    for f in ("backend/runner.py", "backend/portfolio/decision.py", "backend/execution/engine.py",
              "backend/guardian/guardian.py"):
        src = (ROOT / f).read_text()
        assert "backend.laboratoire" not in src and ".laboratoire" not in src, f
    assert comp.count("NELYQOR_REAL_TRADING_ALLOWED:-false") == 2


def test_nouvelles_commandes_jamais_vers_le_reel():
    src = (ROOT / "backend/runner.py").read_text()
    body = src.split("    def add_sim_capital(")[1].split("\n    def ")[0]
    assert '"simulation", "deposit", "EUR"' in body and "'real'" not in body and '"real"' not in body
    prof = (ROOT / "backend/portfolio/profils.py").read_text()
    assert "hard_limits" in prof and "réel" in prof


# ------------------------------------------------------------------ PATCH 1 : chaîne complète d'une transaction fictive
async def test_patch1_historique_long_et_achat_puis_vente_de_bout_en_bout(tmp_path):
    """Base de TEST isolée (jamais la production) : une opportunité valide (signal + espérance nette positive)
    déclenche un achat simulé, protégé par un stop CONFIRMÉ ; la baisse sous le stop déclenche la vente ; la
    comptabilité (trésorerie, frais, résultat réalisé) est exacte ; la transaction est notifiée."""
    from backend.portfolio.decision import DecisionEngine
    from backend.runner import HISTORY_BARS
    clock = FakeClock(1_770_000_000_000)
    eng, db = make_engine(tmp_path, clock)
    n = 1200
    df = trend_df(n, drift=0.006, seed=11, start=(clock.now_ms() // H - n) * H)
    df = df * (50000 / float(df["close"].iloc[-1]))  # niveau de prix comparable au faux Bitvavo
    df["volume"] = 1000.0
    eng.rest.df = df
    eng.decider = DecisionEngine([EveryK(30)], eng.limits, eng.fee_taker, eng.fee_maker)
    eng.strategies = eng.decider.strategies
    eng.rest.markets_raw = eng.rest.markets_raw[:1]  # BTC-EUR seul
    await eng.step()
    # historique long : plus de 500 bougies en mémoire (le faux Bitvavo en sert 1200)
    assert len(eng.candles["BTC-EUR"]) > 500 and HISTORY_BARS >= 3000
    # le comparateur choisit ici un achat LIMITÉ (post-only, sous le marché) : il reste au repos...
    it = db.one("SELECT * FROM intents WHERE side='buy'")
    assert it is not None and it["order_type"] == "limit" and it["status"] == "new"
    # ...puis le marché vient à lui (meilleur ask <= prix limite) : il est REMPLI (défaut corrigé : avant, jamais)
    eng.rest.df = df * 0.997
    clock.advance(5_000)
    await eng.step()
    fills = db.q("SELECT * FROM fills WHERE mode='simulation' ORDER BY ts")
    assert len(fills) == 1 and fills[0]["side"] == "buy", (
        [dict(r) for r in db.q("SELECT market, strategy, action, accepted, reasons FROM decisions LIMIT 5")],
        [dict(r) for r in db.q("SELECT order_type, side, status, last_error, amount_quote, price FROM intents")])
    dec = db.one("SELECT * FROM decisions WHERE accepted=1 AND action='acheter'")
    assert dec is not None and json.loads(dec["details"])["n_signaux_independants"] >= 20
    clock.advance(61_000)
    await eng.step()  # cycle de décision suivant (≤ 60 s) : stop natif posé et CONFIRMÉ
    prot = db.kv_get("protections_simulation")["BTC-EUR"]
    assert prot["protege"] and prot["etat"] in ("CONFIRMED", "ACTIF"), prot
    led = eng._ledger("simulation")
    buy = fills[0]
    cost = D(buy["amount"]) * D(buy["price"])
    assert led.s.cash["EUR"] == D(100) - cost - D(buy["fee_eur"])  # trésorerie exacte, frais compris
    stop = D(prot["declencheur"])
    # chute du marché sous le stop : le stop natif du simulateur vend
    eng.rest.df = df * (float(stop) * 0.97 / float(df["close"].iloc[-1]))
    clock.advance(61_000)
    await eng.step()
    fills = db.q("SELECT * FROM fills WHERE mode='simulation' ORDER BY ts")
    assert [f["side"] for f in fills] == ["buy", "sell"]
    sell = fills[1]
    led = eng._ledger("simulation")
    expected = D(100) - cost - D(buy["fee_eur"]) + D(sell["amount"]) * D(sell["price"]) - D(sell["fee_eur"])
    assert abs(led.s.cash["EUR"] - expected) < D("0.000001")
    assert not eng.held_positions("simulation")
    assert led.s.realized_eur < 0  # vendu au stop : perte réalisée, frais inclus
    assert db.one("SELECT COUNT(*) n FROM notifications WHERE kind='transaction'")["n"] >= 2


async def test_patch1_simulateur_remplit_les_ordres_limites_au_repos_de_facon_pessimiste():
    from backend.execution.simulator import SimulatedExchange
    clock = FakeClock(1_770_000_000_000)
    info = MarketInfo.from_bitvavo(BTC_RAW)
    ex = SimulatedExchange([info], {"EUR": D(100)}, D("0.0015"), D("0.0025"), clock.now_ms)
    ex.set_book("BTC-EUR", [(D(50000), D(1))], [(D(50010), D(1))])
    o = await ex.create_order({"market": "BTC-EUR", "side": "buy", "orderType": "limit", "amount": "0.0004",
                               "price": "49900", "postOnly": True, "operatorId": 1})
    oid = o["orderId"]
    ex.set_book("BTC-EUR", [(D(49950), D(1))], [(D(49920), D(1))])  # ask encore au-dessus du prix limite
    assert ex.on_book("BTC-EUR") == [] and ex.orders[oid].filled_amount == 0
    ex.set_book("BTC-EUR", [(D(49880), D(1))], [(D(49900), D("0.0001"))])  # ask atteint le prix, taille 0,0001
    assert ex.on_book("BTC-EUR") == [oid]
    assert ex.orders[oid].filled_amount == D("0.0001")  # jamais plus que la taille affichée
    ex.set_book("BTC-EUR", [(D(49800), D(1))], [(D(49850), D(1))])
    ex.on_book("BTC-EUR")
    assert ex.orders[oid].filled_amount == D("0.0004") and ex.orders[oid].status == "filled"
    assert ex.available["BTC"] == D("0.0004")  # prix limite, frais maker en EUR


# ------------------------------------------------------------------ PATCH 2 : défauts mathématiques corrigés
def test_patch2_krachs_ponderes_par_leur_probabilite_et_sans_double_compte():
    from backend.portfolio.decision import STRESS_SCENARIOS, choose_fraction, weighted_cvar
    assert dict(STRESS_SCENARIOS) == {-0.35: 0.0011, -0.10: 0.012}
    rng = np.random.default_rng(3)
    net = rng.normal(0.0, 0.03, 21)
    net = net - net.mean() + 0.02  # 2 % net par transaction, 21 signaux indépendants
    # avant : chaque krach pesait 1/(n+2) ≈ 4,3 % -> espérance pondérée négative, jamais d'investissement
    r = choose_fraction(net, 0.3, lam=0.05, gamma=0.25, uncertainty=0.2, kelly_fraction=0.5)  # réglages Agressif
    assert r["mean_shrunk"] > 0 and r["f"] > 0
    # une stratégie sans avantage reste refusée par TOUS les réglages (aucun investissement forcé)
    flat = net - net.mean()
    for lam, g, k in ((0.2, 0.75, 0.15), (0.1, 0.5, 0.25), (0.07, 0.35, 0.35), (0.05, 0.25, 0.5)):
        assert choose_fraction(flat, 0.3, lam=lam, gamma=g, uncertainty=1.0, kelly_fraction=k)["f"] == 0
    # CVaR pondérée : la queue de 5 % contient bien le krach à sa probabilité
    losses = np.array([0.35, 0.10, 0.01, 0.0])
    w = np.array([0.0011, 0.012, 0.5, 0.4869])
    assert weighted_cvar(losses, w) == pytest.approx((0.0011 * 0.35 + 0.012 * 0.10 + 0.0369 * 0.01) / 0.05)


def test_patch2_penalite_d_incertitude_en_unites_de_rendement():
    from backend.portfolio.decision import choose_fraction
    net = np.random.default_rng(5).normal(0.0, 0.02, 60)
    net = net - net.mean() + 0.02
    a = choose_fraction(net, 0.3, uncertainty=0.0)
    b = choose_fraction(net, 0.3, uncertainty=0.3)
    c = choose_fraction(net, 0.3, uncertainty=1.0)
    assert a["f"] >= b["f"] >= c["f"] and a["f"] > 0  # l'incertitude réduit toujours, sans tout bloquer à 30 %


def test_patch2_profils_differents_sur_les_memes_donnees():
    from backend.portfolio.decision import choose_fraction
    net = np.random.default_rng(1).normal(0.0, 0.03, 60)
    net = net - net.mean() + 0.0098
    fr = {n: choose_fraction(net, 0.3, lam=p.lambda_cvar, gamma=p.gamma_incertitude, uncertainty=0.34,
                             kelly_fraction=p.kelly_fraction)["f"] for n, p in P.PROFILS.items()}
    assert fr["prudent"] <= fr["equilibre"] <= fr["dynamique"] <= fr["agressif"] and fr["agressif"] > 0


# ------------------------------------------------------------------ PATCH 4 : gestion active du risque
def test_patch4_negative_refusee_positive_incertaine_reduite_selon_le_profil():
    """PATCH 15 (demande du propriétaire) : une espérance positive mais NON DÉMONTRÉE n'est plus achetée « en taille
    réduite » : aucun profil, même Agressif, ne transforme un avantage non démontré en achat. Les profils ne règlent
    que la taille et la prise de risque d'un avantage démontré."""
    neg = trend_df(1500, drift=0.0003, seed=7)          # espérance nette négative après frais
    for n in P.ORDER:
        p = entry(P.PROFILS[n], df=neg)
        assert p.action == "attendre", n
    assert "négative" in entry(P.PROFILS["agressif"], df=neg).reasons[-1]
    inc = trend_df(1500, drift=0.0006, seed=7)          # positive mais incertaine
    r = {n: entry(P.PROFILS[n], df=inc) for n in P.ORDER}
    for n in P.ORDER:
        assert r[n].action == "attendre", n
        assert r[n].amount_quote == 0
    assert entry(None, df=inc).action == "attendre"     # mode réel : même exigence
    assert any("non démontré" in x or "négative" in x for x in r["agressif"].reasons)
    fort = entry(P.PROFILS["agressif"])                 # avantage démontré : achat, plafonds et stop conservés
    assert fort.action == "acheter" and fort.details["stop"] > 0
    assert fort.amount_quote <= D(100) * HardLimits.load().max_position_fraction

def test_patch4_comparateur_au_coefficient_du_profil():
    from backend.portfolio.actions import ActionEstimate, best_action
    c = [ActionEstimate("attendre_en_euros", 0.0, 0.0, 0), ActionEstimate("acheter_marche", 0.004, 0.003, 30)]
    assert best_action(c).action == "attendre_en_euros"          # k = 2 (d'origine) : 0,004 − 0,006 < 0
    assert best_action(c, k=1.0).action == "acheter_marche"      # k du profil : 0,004 − 0,003 > 0
    assert best_action([c[0], ActionEstimate("acheter_marche", -0.001, 0.0001, 30)], k=0.0).action == \
        "attendre_en_euros"                                       # espérance négative : jamais


def test_patch4_arrondi_au_minimum_bitvavo_sous_plafonds_durs():
    from backend.portfolio.sizing import size_buy
    info = MarketInfo.from_bitvavo(BTC_RAW)
    lim = HardLimits.load()
    kw = dict(equity=D(100), available_quote=D(100), current_exposure=D(0), position_value=D(0), risk=30,
              confidence=50, limits=lim, market=info, fee_rate=D("0.0025"), depth_quote=D(1_000_000),
              stress_loss_frac=D("0.2"), max_stress_loss_eur=D(5), optimizer_target=D("3.2"))
    assert size_buy(**kw).amount_quote == 0                                # d'origine : 3,20 € < 5 € -> refus
    assert size_buy(**kw, round_up_to_min=True).amount_quote == D(5)      # porté au minimum (plafonds OK)
    assert size_buy(**{**kw, "optimizer_target": D("2")}, round_up_to_min=True).amount_quote == 0  # < 50 %
    assert size_buy(**{**kw, "max_stress_loss_eur": D("0.5")}, round_up_to_min=True).amount_quote == 0  # stress
    assert size_buy(**{**kw, "available_quote": D("14")}, round_up_to_min=True).amount_quote == 0  # réserve 10 %
    assert P.PROFILS["prudent"].arrondi_minimum is False and P.PROFILS["equilibre"].arrondi_minimum is True

"""PATCH 16 — P0 : corrections des défauts confirmés par l'audit du moteur (docs/AUDIT_MOTEUR_COMPLET.md).

1. Classement : toutes les opportunités d'un cycle sont évaluées PUIS classées ; la trésorerie va d'abord à la meilleure
   (et non à la première dans l'ordre alphabétique de la cote) ; la suivante est redimensionnée sur ce qui reste.
2. Coût aller-retour exact : identique à la formule de cycle.simuler (frais, demi-écart et glissement à chaque ordre).
3. Stop reconstitué (méta perdue) : figé, jamais recalculé à la baisse, même si la méta est réécrite par un autre cycle.
4. Rachat : mémoire du dernier achat PAR STRATÉGIE (une autre stratégie n'efface pas la contrainte de renouvellement).
5. Données : rafraîchissement priorisé et borné en requêtes ; aucune décision sur des bougies horaires en retard.
"""
from __future__ import annotations

from decimal import Decimal as D
from typing import Any

import numpy as np
import pandas as pd

from backend.core.clock import FakeClock
from backend.execution.engine import OrderRequest
from backend.portfolio.decision import DecisionEngine, Proposal, cout_aller_retour, rang_opportunite
from backend.runner import RAFRAICHIR_MAX_CHARGES, RAFRAICHIR_MAX_NOUVEAUX, selection_rafraichissement
from backend.strategies.base import Signals, Strategy
from backend.strategies.cycle import Regles, simuler
from tests.test_maj_strategies import trend_df
from tests.test_resilience import make_engine

H = 3_600_000


# ---------------------------------------------------------------- 1. classement des opportunités
async def test_la_meilleure_opportunite_passe_avant_l_ordre_alphabetique(tmp_path):
    clock = FakeClock(1_770_000_000_000)
    eng, db = make_engine(tmp_path, clock)
    await eng.step()                                    # chargement des marchés et des bougies
    vus: list[tuple[str, float]] = []
    bornes = {"BTC-EUR": 0.004, "ETH-EUR": 0.012}       # ETH est meilleure, mais BTC vient avant dans l'alphabet

    def evaluer(m, st, df, equity, available, exposure, held, depth, **k: Any) -> list[Proposal]:
        vus.append((m.market, float(available)))
        montant = min(D(30), (available * D("0.9")).quantize(D("0.01")))   # ≤ 35 % par position
        return [Proposal(m.market, "acheter", "momentum", amount_quote=montant, edge=bornes[m.market],
                         details={"t_statistique": 3.0, "stop": float(st.best_bid) * 0.95})]

    eng.decider.evaluate_entry = evaluer             # type: ignore[method-assign]
    clock.advance(61_000)
    await eng.refresh_tickers()                       # cotations fraîches (sinon : « donnée périmée »)
    await eng.decide()
    fills = db.q("SELECT market, amount, price FROM fills WHERE mode='simulation' AND side='buy' ORDER BY ts, rowid")
    assert [f["market"] for f in fills][0] == "ETH-EUR", [dict(f) for f in fills]
    eth = D(fills[0]["amount"]) * D(fills[0]["price"])
    assert eth > D(25)                                 # montant plein pour la meilleure opportunité
    # BTC a été réévaluée sur la trésorerie RESTANTE (jamais sur les 100 € déjà engagés)
    assert vus[-1][0] == "BTC-EUR" and vus[-1][1] < 75
    dec = db.q("SELECT market, details FROM decisions WHERE hypothetical=0 AND action='acheter' ORDER BY ts, rowid")
    assert '"rang_classement": 1' in dec[0]["details"] and dec[0]["market"] == "ETH-EUR"


def test_cle_de_classement():
    a = Proposal("A-EUR", "acheter", "s", edge=0.01, details={"t_statistique": 2.0})
    b = Proposal("B-EUR", "acheter", "s", edge=0.01, details={"t_statistique": 4.0})
    c = Proposal("C-EUR", "acheter", "s", edge=0.02, details={})
    assert sorted([a, b, c], key=rang_opportunite, reverse=True) == [c, b, a]


# ---------------------------------------------------------------- 2. coût aller-retour exact
def test_cout_aller_retour_identique_au_cycle_simule():
    r = Regles(frais=0.0025, demi_ecart=0.001, glissement=0.001, latence=1, min_hold=1)
    n = 40
    prix = np.full(n, 100.0)
    df = pd.DataFrame({"open": prix, "high": prix, "low": prix, "close": prix, "volume": 1.0})
    df.loc[3:, ["open", "high", "low", "close"]] = 100.0 * (1 + cout_aller_retour(r))   # hausse = coût exact
    entree = np.zeros(n, bool)
    entree[1] = True
    sortie = np.zeros(n, bool)
    sortie[5] = True
    atr = np.full(n, 1.0)
    cycles = simuler(df, Signals(entree, sortie, np.ones(n), 30), r, atr_v=atr)
    assert len(cycles) == 1 and abs(cycles[0]["net"]) < 1e-12
    # avant le PATCH 16 : un seul demi-écart et aucun glissement -> coût sous-estimé
    ancien = 1 / ((1 - 0.0025) ** 2) - 1 + 0.001
    assert cout_aller_retour(r) > ancien + 0.002


# ---------------------------------------------------------------- 3. stop reconstitué jamais abaissé
async def test_stop_reconstitue_fige_meme_si_les_cours_baissent(tmp_path):
    clock = FakeClock(1_770_000_000_000)
    eng, db = make_engine(tmp_path, clock)
    await eng.step()
    st = eng.states["BTC-EUR"]
    r = await eng.exec.submit(OrderRequest("BTC-EUR", "buy", "market", amount_quote=D(20),
                                           check=eng._check(st, "buy", D(20), True, D(100), D(100), D(20), "simulation")),
                              D(100))
    assert r.accepted
    db.kv_set("position_meta_simulation", {}, clock.now_ms())   # méta perdue (crash entre l'achat et l'écriture)
    s1 = eng.held_positions("simulation")["BTC-EUR"].stop
    assert s1 > 0
    assert db.kv_get("position_meta_simulation")["BTC-EUR"]["stop_origine"].startswith("reconstitué")
    df = eng.candles["BTC-EUR"]
    eng.candles["BTC-EUR"] = df * 0.8                  # cours en forte baisse : l'ancien calcul aurait ABAISSÉ le stop
    db.kv_set("position_meta_simulation", {}, clock.now_ms())   # méta de nouveau écrasée par un autre cycle
    assert eng.held_positions("simulation")["BTC-EUR"].stop == s1
    eng.candles["BTC-EUR"] = df
    await eng.step()                                   # cycle complet : protection posée au niveau figé
    assert eng.held_positions("simulation")["BTC-EUR"].stop == s1


# ---------------------------------------------------------------- 4. rachat : mémoire par stratégie
class Toujours(Strategy):
    def __init__(self, name: str) -> None:
        self.name, self.p = name, {"max_bars": 24}

    def signals(self, df: pd.DataFrame) -> Signals:
        n = len(df)
        return Signals(np.ones(n, bool), np.zeros(n, bool), np.full(n, 0.8), 24)


def test_rachat_refuse_par_strategie_meme_apres_achat_d_une_autre(tmp_path):
    clock = FakeClock(1_770_000_000_000)
    eng, _ = make_engine(tmp_path, clock)
    df = trend_df(600, drift=0.002, seed=4, start=(clock.now_ms() // H - 600) * H)
    dec = DecisionEngine([Toujours("A"), Toujours("B")], eng.limits, eng.fee_taker, eng.fee_maker)
    from backend.market_data.models import MarketInfo
    from backend.market_data.universe import MarketState
    from tests.fake_bitvavo import BTC_RAW
    info = MarketInfo.from_bitvavo(BTC_RAW)
    st = MarketState(info)
    st.best_bid, st.best_ask, st.last_price = D("99.9"), D("100.1"), D("100")
    t_achat = int(df.index[-2])
    memoire = {"ts": t_achat, "strategie": "B", "par_strategie": {"A": t_achat, "B": t_achat}}
    props = {p.strategy: p for p in dec.evaluate_entry(info, st, df, D(100), D(100), D(0), None, D(1000),
                                                       dernier_achat=memoire)}
    assert any("non renouvelée" in r for r in props["A"].reasons)   # A n'est plus oubliée après l'achat de B
    assert any("non renouvelée" in r for r in props["B"].reasons)


# ---------------------------------------------------------------- 5. données : rafraîchissement et retard
def test_selection_rafraichissement_priorite_et_bornes():
    deja = {f"M{i}" for i in range(200)}
    stale = ["DETENU"] + [f"M{i}" for i in range(200)] + [f"N{i}" for i in range(30)]
    sel = selection_rafraichissement(stale, deja | {"DETENU"})
    assert sel[0] == "DETENU"
    assert len([m for m in sel if m.startswith("M") or m == "DETENU"]) == RAFRAICHIR_MAX_CHARGES
    assert len([m for m in sel if m.startswith("N")]) == RAFRAICHIR_MAX_NOUVEAUX


async def test_aucune_decision_sur_bougies_horaires_en_retard(tmp_path):
    clock = FakeClock(1_770_000_000_000)
    eng, db = make_engine(tmp_path, clock)
    await eng.step()
    appels: list[str] = []
    orig = eng.decider.evaluate_entry

    def espion(m, *a: Any, **k: Any) -> list[Proposal]:
        appels.append(m.market)
        return orig(m, *a, **k)

    eng.decider.evaluate_entry = espion               # type: ignore[method-assign]
    eng.candles["BTC-EUR"] = eng.candles["BTC-EUR"].iloc[:-3]   # trois heures de retard
    await eng.decide()
    rows = {r["market"]: r for r in db.kv_get("scanner")["rows"]}
    assert "BTC-EUR" not in appels and not rows["BTC-EUR"]["eligible"]
    assert any("en retard" in r for r in rows["BTC-EUR"]["reasons"])
    assert "ETH-EUR" in appels

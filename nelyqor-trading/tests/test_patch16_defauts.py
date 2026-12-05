"""PATCH 16 — les quatre défauts techniques restés ouverts après la consolidation :
1. horodatage de RÉCEPTION par bougie (première réception conservée, révisions comptées, jamais remplacées en silence) ;
2. chaîne décision → intention → ordre → exécution vérifiable de bout en bout ;
3. UNKNOWN : survit au redémarrage, jamais resoumis, achats bloqués ; NOT_PLACED libère la réservation sans resoumission ;
4. minimum protégeable distinct du minimum d'achat ; aucun arrondi vers le haut pour RENFORCER une position."""
from __future__ import annotations

import json
from decimal import Decimal as D
from typing import Any

from backend.core.clock import FakeClock
from backend.core.config import HardLimits
from backend.execution.engine import ExecutionEngine, OrderRequest
from backend.guardian.guardian import Guardian, State
from backend.market_data.bitvavo_rest import BitvavoError, OrderStatusUnknown
from backend.portfolio.decision import Proposal
from backend.portfolio.sizing import min_achat_protegeable, size_buy
from tests.conftest import STATE_KEY
from tests.test_orders import chk
from tests.test_resilience import make_engine

H = 3_600_000


# ---------------------------------------------------------------- 1. réception des bougies
def _rows(t0: int, closes: list[str]) -> list[list[str]]:
    return [[str(t0 + i * H), c, c, c, c, "1"] for i, c in enumerate(closes)]


def test_bougie_premiere_reception_conservee_et_revision_comptee(tmp_path):
    clock = FakeClock(1_770_000_000_000)
    eng, db = make_engine(tmp_path, clock)
    t0 = (clock.now_ms() // H - 5) * H
    eng._store_candles("ZZZ-EUR", _rows(t0, ["1", "2", "3"]), clock.now_ms())
    premiere = clock.now_ms()
    clock.advance(600_000)
    # même contenu reçu de nouveau : l'heure de première réception ne bouge pas
    eng._store_candles("ZZZ-EUR", _rows(t0, ["1", "2", "3"]), clock.now_ms())
    recus = {int(r["ts"]): int(r["received_ms"]) for r in db.q(
        "SELECT ts, received_ms FROM candles WHERE market='ZZZ-EUR'")}
    assert set(recus.values()) == {premiere}
    assert db.kv_get("bougies_revisees", 0) == 0
    # la source RÉVISE la deuxième bougie : nouvelle heure de réception, révision comptée
    clock.advance(600_000)
    eng._store_candles("ZZZ-EUR", _rows(t0, ["1", "2.5", "3"]), clock.now_ms())
    rows = {int(r["ts"]): r for r in db.q("SELECT * FROM candles WHERE market='ZZZ-EUR'")}
    assert rows[t0 + H]["close"] == "2.5" and int(rows[t0 + H]["received_ms"]) == clock.now_ms()
    assert int(rows[t0]["received_ms"]) == premiere and int(rows[t0 + 2 * H]["received_ms"]) == premiere
    assert db.kv_get("bougies_revisees") == 1


def test_bougie_en_cours_jamais_stockee(tmp_path):
    clock = FakeClock(1_770_000_000_000)
    eng, db = make_engine(tmp_path, clock)
    t_cours = clock.now_ms() // H * H
    eng._store_candles("ZZZ-EUR", _rows(t_cours, ["1"]), clock.now_ms())
    assert db.one("SELECT COUNT(*) n FROM candles WHERE market='ZZZ-EUR'")["n"] == 0


# ---------------------------------------------------------------- 2. décision -> intention -> exécution
def _acheteur(eng: Any) -> None:
    def evaluer(m, st, df, equity, available, exposure, held, depth, **k: Any) -> list[Proposal]:
        if m.market != "ETH-EUR" or held is not None:
            return [Proposal(m.market, "attendre", "-", reasons=["test"])]
        return [Proposal(m.market, "acheter", "momentum", amount_quote=D(30), edge=0.01,
                         details={"t_statistique": 3.0, "stop": float(st.best_bid) * 0.95})]
    eng.decider.evaluate_entry = evaluer


async def test_decision_liee_a_intention_et_executions(tmp_path):
    clock = FakeClock(1_770_000_000_000)
    eng, db = make_engine(tmp_path, clock)
    await eng.step()
    _acheteur(eng)
    clock.advance(61_000)
    await eng.step()
    dec = [r for r in db.q("SELECT * FROM decisions WHERE market='ETH-EUR' AND action='acheter' AND accepted=1")]
    assert len(dec) == 1
    iid = json.loads(dec[0]["details"])["intent_id"]
    intent = db.one("SELECT * FROM intents WHERE id=?", (iid,))
    assert intent is not None and intent["market"] == "ETH-EUR" and intent["side"] == "buy"
    fills = db.q("SELECT * FROM fills WHERE intent_id=?", (iid,))
    assert fills and all(f["exchange_order_id"] == intent["exchange_order_id"] for f in fills)
    # aucune exécution orpheline : chaque exécution remonte à une intention
    assert db.one("SELECT COUNT(*) n FROM fills WHERE intent_id NOT IN (SELECT id FROM intents)")["n"] == 0


# ---------------------------------------------------------------- 3. UNKNOWN / NOT_PLACED
async def test_unknown_survit_au_redemarrage_sans_resoumission(db, sim, btc, clock, limits):
    async def boom(*a, **k):
        raise OrderStatusUnknown("réseau")

    g = Guardian(db, limits, real_server_flag=False, role="engine", now_ms=clock.now_ms, state_key=STATE_KEY)
    g.init_state()
    eng = ExecutionEngine(db, sim, g, {"BTC-EUR": btc}, "simulation", 42, clock.now_ms)
    sim.fail_next = "timeout_after_accept"
    vrai_get_order = sim.get_order
    sim.get_order = boom
    r = await eng.submit(OrderRequest("BTC-EUR", "buy", "market", amount_quote=D("20"), check=chk("20")), D(100))
    assert r.status == "UNKNOWN" and sim.create_calls == 1
    # redémarrage : nouveaux objets sur la même base ; la recherche échoue encore
    g2 = Guardian(db, limits, real_server_flag=False, role="engine", now_ms=clock.now_ms, state_key=STATE_KEY)
    eng2 = ExecutionEngine(db, sim, g2, {"BTC-EUR": btc}, "simulation", 42, clock.now_ms)
    assert await eng2.recover() == ["UNKNOWN"]
    assert sim.create_calls == 1                         # jamais resoumis
    assert g2.state == State.PAUSE
    r2 = await eng2.submit(OrderRequest("BTC-EUR", "buy", "market", amount_quote=D("5"), check=chk("5")), D(100))
    assert not r2.accepted and sim.create_calls == 1     # achats bloqués tant que l'inconnu n'est pas tranché
    # l'échange répond enfin : l'ordre accepté avant le timeout est retrouvé et appliqué UNE fois
    sim.get_order = vrai_get_order
    await eng2.recover()
    await eng2.recover()
    row = db.one("SELECT status FROM intents WHERE id=?", (r.intent_id,))
    assert row["status"] == "filled" and sim.create_calls == 1
    n = db.one("SELECT COUNT(*) n FROM fills WHERE intent_id=?", (r.intent_id,))["n"]
    assert n >= 1
    await eng2.recover()
    assert db.one("SELECT COUNT(*) n FROM fills WHERE intent_id=?", (r.intent_id,))["n"] == n


async def test_not_placed_libere_la_reservation_sans_resoumettre(db, sim, btc, clock, guardian):
    async def absent(*a, **k):
        raise BitvavoError(404, 240, "No order found")

    async def aucun_trade(*a, **k):
        return []

    guardian.init_state()
    eng = ExecutionEngine(db, sim, guardian, {"BTC-EUR": btc}, "simulation", 42, clock.now_ms)
    sim.fail_next = "timeout_before_accept"
    sim.get_order, sim.trades = absent, aucun_trade
    r = await eng.submit(OrderRequest("BTC-EUR", "buy", "market", amount_quote=D("20"), check=chk("20")), D(100))
    assert r.status == "UNKNOWN"
    clock.advance(eng.access_window_ms + 10_000)
    assert await eng.recover() == ["NOT_PLACED"]
    row = db.one("SELECT * FROM intents WHERE id=?", (r.intent_id,))
    assert D(row["reserved_quote"]) == 0 and sim.create_calls == 1
    assert await eng.recover() == []                     # état terminal : plus jamais repris ni resoumis


# ---------------------------------------------------------------- 4. minimum protégeable
def _taille(btc, **kw):
    base = dict(equity=D(1000), available_quote=D(1000), current_exposure=D(0), position_value=D(0),
                limits=HardLimits.load(), market=btc, fee_rate=D("0.0025"), depth_quote=D(10_000),
                stress_loss_frac=D("0.1"), max_stress_loss_eur=D(5), optimizer_target=D("5.2"),
                cap_base_fraction=D("1"), risk=10.0, confidence=1.0)
    base.update(kw)
    return size_buy(**base)


def test_minimum_protegeable_superieur_au_minimum_d_achat(btc):
    m = min_achat_protegeable(btc, D(50_000), D(47_500))
    assert m is not None and m > btc.min_order_quote          # ~5 % de stop : 5 € ne suffisent pas à le poser
    r = _taille(btc, min_protegeable=m)
    assert r.amount_quote == 0 and r.binding == "minimum_protegeable"
    assert any("minimum protégeable" in x for x in r.reasons)
    # le même montant passe sans stop exigé : les deux minimums sont bien distincts
    assert _taille(btc).amount_quote >= btc.min_order_quote


def test_pas_d_arrondi_vers_le_haut_pour_renforcer(btc):
    """L'arrondi au minimum (profil 100 €) n'ouvre qu'une position ; `decision` ne l'active jamais si une position
    existe (held) : le dimensionnement refuse alors le montant inférieur au minimum."""
    r = _taille(btc, optimizer_target=D("3"), position_value=D(10), round_up_to_min=False)
    assert r.amount_quote == 0
    src = open("backend/portfolio/decision.py", encoding="utf-8").read()
    assert "profil.arrondi_minimum and held is None" in src

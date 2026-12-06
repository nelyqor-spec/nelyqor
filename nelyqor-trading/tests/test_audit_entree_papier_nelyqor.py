"""Reproduction diagnostique au commit c8b1a709. Pas de connexion Bitvavo."""
from dataclasses import replace
from decimal import Decimal as D

import pytest

from backend.core.clock import FakeClock
from backend.core.config import Settings
from backend.execution.simulator import SimulatedExchange
from backend.portfolio.sizing import min_achat_protegeable
from backend.runner import Engine
from backend.storage.db import Database
from tests.conftest import STATE_KEY
from tests.fake_bitvavo import FakePublic

M = "BTC-EUR"
T = 1_770_000_000_000


async def make(tmp_path, capital, ask_qty):
    clock = FakeClock(T)
    settings = Settings(db_path=tmp_path / "paper.db", initial_capital_eur=D(capital),
                        role="engine", real_trading_server_flag=False, secrets_dir=tmp_path)
    fake = FakePublic(clock)
    fake.markets_raw = fake.markets_raw[:1]
    db = Database(settings.db_path)
    eng = Engine(settings, db, fake, clock, state_key=STATE_KEY)
    eng.start()
    await eng.step()
    assert eng.real_exec is None and eng.exec is eng.paper_exec
    assert isinstance(eng.exec.ex, SimulatedExchange)
    assert db.one("SELECT count(*) n FROM fills")["n"] == 0
    st = eng.states[M]
    eng.exec.ex.set_book(M, [(st.best_bid, D(1))], [(st.best_ask, D(ask_qty))])
    return eng, db, st


def observed(db):
    fills = db.q("SELECT amount, price, fee FROM fills WHERE side='buy'")
    return (sum(D(f["amount"])*D(f["price"]) for f in fills),
            sum(D(f["amount"]) for f in fills),
            sum(D(f["fee"]) for f in fills))


def proposes(e, st, now):
    px = float(st.best_ask)
    e.seconde({M: dict(prix=px, ask=px, bid=float(st.best_bid), spread_bps=2, var_60s=.08,
                      var_5min=.1, acceleration=.02, pression_acheteuse_30s=.8, afflux_transactions=4,
                      desequilibre_carnet=.3, liquidite_eur_1pct=10000, tendances={"5m": "haussière"})}, now)


@pytest.mark.parametrize("capital, scenario, qty, status", [
    (100, "normal", "1", None),
    (500, "normal", "1", "filled"),
    (500, "mince", "0.00006", "filled"),
    (500, "zéro", "0.000000001", "canceledMarketProtection"),
    (500, "reject", "1", "rejected"),
    (500, "timeout_before_accept", "1", "UNKNOWN"),
    (500, "timeout_after_accept", "1", "filled"),
    (500, "deux niveaux", "0.0002", "filled"),
])
async def test_event_vers_journal(tmp_path, capital, scenario, qty, status):
    eng, db, st = await make(tmp_path, capital, qty)
    assert eng.evenementiel is not None
    assert eng.set_radar_mode("simulation")["ok"]
    e = eng.evenementiel
    sent = []
    e.notifier = lambda *x: sent.append(x)
    e.capital = float(capital)
    e.surveiller(M, "fixture", "fixture", T + 60000)
    if scenario in ("reject", "timeout_before_accept", "timeout_after_accept"):
        eng.exec.ex.fail_next = scenario
    if scenario == "deux niveaux":
        px = st.best_ask
        eng.exec.ex.set_book(M, [(st.best_bid, D(1))], [(px, D(qty)), (px + D(10), D(1))])
    proposes(e, st, T)
    proposes(e, st, T + 1000)
    assert not e.positions and not sent
    assert not db.q("SELECT * FROM opportunites WHERE statut='ouverte'")
    eng.sauver_evenementiel()
    assert not db.kv_get("evenementiel_etat")["positions"]
    if capital == 100:
        assert not e.ordres
    else:
        assert len(e.ordres) == 1 and e.ordres[0]["montant_eur"] == 25
        assert e.engage() == pytest.approx(25.0625)
    soumettre = eng.exec.submit

    async def avec_photo_concurrente(req, cash):
        assert M in e.achats_en_soumission and not e.positions
        assert e.engage() == pytest.approx(25.0625)
        proposes(e, st, T + 2000)
        assert not e.ordres
        return await soumettre(req, cash)

    eng.exec.submit = avec_photo_concurrente
    await eng.executer_evenementiel()
    assert not e.achats_en_soumission
    row = db.one("SELECT status, amount_quote FROM intents WHERE side='buy'")
    gross, amount, fee = observed(db)
    ev_row = db.one("SELECT statut, prix_entree, quantite, frais_eur FROM opportunites")
    assert (row["status"] if row is not None else None) == status
    held = eng.held_positions("simulation")
    if status == "filled":
        p = e.positions[M]
        assert p.qte == pytest.approx(float(amount))
        assert p.cout == pytest.approx(float(gross + fee))
        assert p.entree == pytest.approx(float(gross / amount))
        assert held[M].qty == amount
        assert eng._ledger("simulation").s.cash["EUR"] == D(capital) - gross - fee
        assert ev_row["statut"] == "ouverte"
        assert float(ev_row["frais_eur"]) == pytest.approx(float(fee))
        assert len(sent) == 1 and sent[0][0] == "Opportunité exploitée"
        if scenario == "mince":
            assert 0 < gross < D(5) and amount < st.info.min_order_base
        elif scenario == "deux niveaux":
            assert len(db.q("SELECT * FROM fills WHERE side='buy'")) == 2
            assert p.entree > float(st.best_ask)
    else:
        assert gross == 0 and M not in e.positions and M not in held and not sent
        assert M not in (db.kv_get("position_meta_simulation") or {})
        assert ev_row["statut"] == "non_exploitee"
    await eng.executer_evenementiel()
    assert len(sent) <= 1
    assert db.one("SELECT COUNT(*) n FROM intents WHERE side='buy'")["n"] == int(status is not None)
    print("EVENT CORRIGÉ", capital, scenario, status, gross, amount, fee)


@pytest.mark.parametrize("budget", [D("4.99"), D("5.00"), D("5.02"), D("6.00"), D("7.00")])
async def test_horizon_plafond_restraint(tmp_path, budget):
    eng, db, st = await make(tmp_path, 100, "1")
    eng.limits = replace(eng.limits, max_position_fraction=budget / D(100))
    eng.guardian.limits = eng.limits
    stop = st.best_bid * D(".97")
    mn = min_achat_protegeable(st.info, st.best_ask, stop)
    await eng._entree_horizon({"marche": M, "candidat": {"strategie": "fixture",
                             "stop": float(stop), "horizon": "court terme"}}, T)
    row = db.one("SELECT status, amount_quote FROM intents WHERE side='buy'")
    gross, amount, fee = observed(db)
    if budget < D(5):
        assert row is None and gross == 0
    else:
        assert row["status"] == "filled"
        assert gross + fee <= budget
        assert (gross < D(5)) == (budget == D(5))
        assert (amount * stop < D(5)) == (budget < D(6))
        assert (budget < mn) == (budget < D(7))
        assert (amount < st.info.min_order_base) == (budget < D(7))
    print("HORIZON", budget, dict(row) if row else None, gross, amount, fee, "stop", amount * stop, "minimum", mn)

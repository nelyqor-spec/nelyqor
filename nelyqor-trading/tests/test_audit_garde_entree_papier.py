"""Contrôle du carnet et du minimum au stop, avec le seul exécuteur synthétique."""
from dataclasses import replace
from decimal import Decimal as D

import pytest

from backend.execution.engine import ExecutionEngine, OrderRequest
from backend.execution.simulator import SimulatedExchange
from backend.market_data.bitvavo_rest import BitvavoError
from tests.test_audit_entree_papier_nelyqor import M, T, make, observed, proposes


@pytest.mark.parametrize("test,qty,statut", [
    ("normal", "1", "filled"),
    ("partiel valide", "0.00012", "filled"),
    ("carnet sous minimum", "0.00006", "rejected"),
    ("sous pas", "0.000000001", "rejected"),
])
async def test_evenementiel_protegeable_au_carnet_courant(tmp_path, test, qty, statut):
    eng, db, st = await make(tmp_path, 500, "1")
    eng.precontrole_papier = True
    assert eng.set_radar_mode("simulation")["ok"]
    e = eng.evenementiel
    e.capital = 500
    e.surveiller(M, "fixture", "fixture", T + 120000)
    proposes(e, st, T)
    assert e.ordres[0]["montant_eur"] == 25
    # Le carnet au signal était suffisant. Celui vu lors de la soumission est contrôlé.
    eng.paper.set_book(M, [(st.best_bid, D(1))], [(st.best_ask, D(qty))])
    livre_avant = dict(eng.paper.books[M].asks)
    await eng.executer_evenementiel()
    row = db.one("SELECT status, amount_quote, last_error FROM intents WHERE side='buy'")
    assert row["status"] == statut and D(row["amount_quote"]) == D(25)
    gross, base, fee = observed(db)
    if statut == "filled":
        assert D(5) <= gross and gross + fee <= D(25)
        assert base >= st.info.min_order_base
        assert e.positions[M].qte == pytest.approx(float(base))
        if test == "partiel valide":
            assert base == D(qty)
    else:
        assert base == 0 and M not in e.positions
        assert "précontrôle papier" in row["last_error"]
        assert eng.paper.books[M].asks == livre_avant
        assert eng.paper.available["EUR"] == D(500)
    print("EV", test, statut, "hors frais", gross, "quantité", base)


@pytest.mark.parametrize("budget,franchi,statut", [
    ("5", False, "rejected"), ("5.02", False, "rejected"), ("6", False, "rejected"),
    ("7", False, "filled"), ("7", True, "rejected"),
])
async def test_horizon_avec_stop_connu(tmp_path, budget, franchi, statut):
    eng, db, st = await make(tmp_path, 100, "1")
    eng.precontrole_papier = True
    eng.limits = replace(eng.limits, max_position_fraction=D(budget) / D(100))
    eng.guardian.limits = eng.limits
    stop = st.best_bid * (D(".97") if not franchi else D(1))
    await eng._entree_horizon({"marche": M, "candidat": {"strategie": "fixture",
                             "stop": float(stop), "horizon": "court terme"}}, T)
    row = db.one("SELECT status, amount_quote, last_error FROM intents WHERE side='buy'")
    assert row["status"] == statut and D(row["amount_quote"]) == D(budget)
    gross, qty, fee = observed(db)
    assert (qty > 0) == (statut == "filled")
    assert gross + fee <= D(budget)
    if franchi:
        assert "stop déjà franchi" in row["last_error"]
    print("HORIZON", budget, franchi, statut, "hors frais", gross, "quantité", qty)


async def test_plan_identique_au_sweep_standard_sur_plusieurs_niveaux(btc):
    x, y = [SimulatedExchange([btc], {"EUR": D(100)}) for _ in range(2)]
    for ex in x, y:
        ex.set_book(M, [(49990, D(1))], [(50000, D(".0002")), (50010, D(".0001")), (50030, D(1))])
    body = {"operatorId": 1, "market": M, "side": "buy", "orderType": "market", "amountQuote": "25"}
    a = await x.create_order(body)
    b = await y.create_order(body, stop_papier=D(48000))
    assert len(a["fills"]) == len(b["fills"]) == 3
    for field in ("status", "filledAmount", "filledAmountQuote", "feePaid"):
        assert a[field] == b[field]
    assert x.available == y.available and x.books[M].asks == y.books[M].asks


async def test_protection_absente_du_marche_refus_conservateur(btc):
    sans_stop = replace(btc, order_types=["market"])
    x = SimulatedExchange([sans_stop], {"EUR": D(100)})
    x.set_book(M, [(49990, D(1))], [(50000, D(1))])
    body = {"operatorId": 1, "market": M, "side": "buy", "orderType": "market", "amountQuote": "25"}
    with pytest.raises(BitvavoError, match="stopLoss indisponible"):
        await x.create_order(body, stop_papier=D(48000))
    assert x.available["EUR"] == D(100) and not x.orders


@pytest.mark.parametrize("mode", ["simulation", "real"])
async def test_option_pas_transmise_a_un_client_non_simulateur(mode, db, guardian, btc, clock):
    class ClientTemoin:
        async def create_order(self, body):
            raise AssertionError("aucune soumission distante")

    ex = ExecutionEngine(db, ClientTemoin(), guardian, {M: btc}, mode, 42, clock.now_ms)
    r = await ex.submit(OrderRequest(M, "buy", "market", amount_quote=D(25), stop_papier=D(48000)), D(100))
    assert not r.accepted and r.status == "REFUSED"
    assert not db.q("SELECT * FROM intents")

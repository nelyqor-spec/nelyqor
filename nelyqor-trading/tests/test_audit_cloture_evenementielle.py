"""Diagnostic local : comparaison de la clôture du radar avec les fills du portefeuille papier."""
from decimal import Decimal as D

import pytest

from tests.test_audit_entree_papier_nelyqor import M, T, make, observed, proposes
from tests.test_audit_reprise_evenementiel import ventes

ACTIVE = "('awaitingTrigger','new','partiallyFilled')"


def stops(db):
    return db.one(f"SELECT COUNT(*) n FROM intents WHERE side='sell' AND order_type='stopLoss' AND status IN {ACTIVE}")["n"]


@pytest.mark.parametrize("scenario,status,bid_qty", [
    ("normal", "filled", "1"),
    ("retournement", "filled", "1"),
    ("rejet", "rejected", "1"),
    ("carnet sous le pas", "canceledMarketProtection", "0.000000001"),
    ("carnet partiel", "filled", "0.0001"),
    ("timeout avant", "UNKNOWN", "1"),
    ("timeout après", "filled", "1"),
])
async def test_declaration_de_cloture_vs_execution(tmp_path, scenario, status, bid_qty):
    eng, db, st = await make(tmp_path, 500, "1")
    assert eng.set_radar_mode("simulation")["ok"]
    e = eng.evenementiel
    e.capital = 500
    e.surveiller(M, "fixture", "fixture", T + 120000)
    proposes(e, st, T)
    await eng.executer_evenementiel()
    qty = eng.held_positions("simulation")[M].qty
    position = e.positions[M]
    assert qty > 0
    eng.clock.advance(2000)
    await eng.step()
    assert stops(db) == 1
    assert eng.held_positions("simulation")[M].qty == qty
    eng.clock.advance(1000)
    eng.rest.df = eng.rest.df * (position.entree * 1.03 / eng.rest._px())
    await eng.refresh_tickers()
    st = eng.states[M]
    assert st.best_bid > D(str(position.stop))
    eng.paper.set_book(M, [(st.best_bid, D(bid_qty))], [(st.best_ask, D(1))])
    if scenario == "rejet":
        # Le stop hébergé a été relevé, alors que la métadonnée conserve le stop initial.
        protection = eng.protect["simulation"]
        seuil = D(str(position.entree)) * D(".995")
        relev = await protection.ensure(M, qty, seuil, st.best_bid)
        assert relev.protected and relev.trigger >= seuil
    if scenario in ("rejet", "timeout avant", "timeout après"):
        eng.paper.fail_next = {"rejet": "reject", "timeout avant": "timeout_before_accept",
                               "timeout après": "timeout_after_accept"}[scenario]
    photo = {"bid": float(st.best_bid), "pression_acheteuse_30s": .2, "var_10s": -.01,
             "liquidite_eur_1pct": 10000}
    notifications = []
    e.notifier = lambda *x: notifications.append(x)
    e.seconde({M: photo}, eng.clock.now_ms())
    e.seconde({M: photo}, eng.clock.now_ms())
    assert len(e.ordres) == 1 and e.ordres[0]["part"] == 1
    assert ventes(db) == 0
    assert db.one("SELECT statut FROM opportunites WHERE id=?", (position.id,))["statut"] == "ouverte"
    assert not e.clos and M in e.positions and not notifications
    if scenario == "retournement":
        eng.clock.advance(1000)
        eng.rest.df = eng.rest.df * (position.entree * .985 / eng.rest._px())
        await eng.refresh_tickers()
        assert stops(db) == 1 and ventes(db) == 0
    soumettre = eng.exec.submit

    async def photo_concurrente(req, cash):
        if req.side == "sell" and req.order_type == "market":
            e.seconde({M: photo}, eng.clock.now_ms())
            assert not e.ordres
        return await soumettre(req, cash)

    eng.exec.submit = photo_concurrente
    await eng.executer_evenementiel()
    row = db.one("SELECT status FROM intents WHERE side='sell' AND order_type='market'")
    assert row is not None and row["status"] == status
    sold = ventes(db)
    h = eng.held_positions("simulation").get(M)
    reste = h.qty if h else D(0)
    assert qty == sold + reste
    cout = observed(db)[0] + observed(db)[2]

    def sorties():
        return db.q("SELECT amount, price, fee FROM fills WHERE side='sell'")

    recu = sum((D(x["amount"]) * D(x["price"]) - D(x["fee"]) for x in sorties()), D(0))
    assert eng._ledger("simulation").s.cash["EUR"] == D(500) - cout + recu
    rapport = db.one("SELECT statut, resultat_eur FROM opportunites WHERE id=?", (position.id,))
    if scenario in ("normal", "retournement", "timeout après"):
        assert sold == qty and M not in e.positions
        assert len(e.clos) == 1 and len(notifications) == 1 and rapport["statut"] == "close"
        assert float(rapport["resultat_eur"]) == pytest.approx(float(recu - cout), abs=1e-10)
        assert (D(rapport["resultat_eur"]) < 0) == (scenario == "retournement")
        assert stops(db) == 0
    else:
        assert not e.clos and rapport["statut"] == "ouverte" and not notifications
        assert M in e.positions and float(reste) == pytest.approx(e.positions[M].qte)
        assert stops(db) == int(scenario != "timeout avant")
        if scenario == "rejet":
            replacé = await protection.status(M, reste)
            assert replacé.protected and replacé.trigger >= relev.trigger
        assert e.positions[M].sortie_a_reconcilier == (scenario == "timeout avant")
        eng.sauver_evenementiel()
        sauvee = db.kv_get("evenementiel_etat")["positions"][M]
        assert sauvee["qte"] == pytest.approx(float(reste))
        if scenario != "timeout avant":
            e.seconde({M: photo}, eng.clock.now_ms())
            assert not e.ordres
        else:
            eng.clock.advance(60_000)
            e.seconde({M: photo}, eng.clock.now_ms())
            assert not e.ordres
    print(scenario, "ordre", status, "acheté", qty, "vendu", sold, "reste", reste,
          "P&L radar", rapport["resultat_eur"], "stops immédiats", stops(db))
    if scenario == "carnet partiel":
        # Deux remplissages confirmés de deux intentions; aucun coût d'achat compté deux fois.
        assert sold == D(bid_qty) and e.positions[M].recu == pytest.approx(float(recu))
        eng.clock.advance(16_000)
        await eng.refresh_tickers()
        e.seconde({M: photo}, eng.clock.now_ms())
        assert len(e.ordres) == 1
        await eng.executer_evenementiel()
        assert ventes(db) == qty and M not in e.positions and len(notifications) == 1
        total = sum((D(x["amount"]) * D(x["price"]) - D(x["fee"]) for x in sorties()), D(0))
        assert e.clos[-1]["resultat_eur"] == pytest.approx(float(total - cout), abs=1e-10)


async def test_stop_execute_pendant_annulation_non_attribue_au_signal_eventiel(tmp_path):
    eng, db, st = await make(tmp_path, 500, "1")
    assert eng.set_radar_mode("simulation")["ok"]
    e = eng.evenementiel
    e.capital = 500
    e.surveiller(M, "fixture", "fixture", T + 120000)
    proposes(e, st, T)
    await eng.executer_evenementiel()
    qty = eng.held_positions("simulation")[M].qty
    position = e.positions[M]
    eng.clock.advance(2000)
    await eng.step()
    protection = eng.protect["simulation"]
    stop = await protection.status(M, qty)
    assert stop.protected and stop.trigger
    e.seconde({M: {"bid": float(st.best_bid), "pression_acheteuse_30s": .2, "var_10s": -.01}},
              eng.clock.now_ms())
    assert len(e.ordres) == 1
    annuler = protection.release_for_exit

    async def stop_pendant_annulation(market):
        eng.paper.set_book(M, [(stop.trigger * D(".99"), D(1))], [(st.best_ask, D(1))])
        assert eng.paper.check_triggers(M)
        await eng.exec.refresh_open()
        return await annuler(market)

    protection.release_for_exit = stop_pendant_annulation
    await eng.executer_evenementiel()
    assert ventes(db) == qty and not eng.held_positions("simulation")
    assert not db.q("SELECT * FROM intents WHERE side='sell' AND order_type='market'")
    assert not e.clos and position.sortie_a_reconcilier
    assert db.one("SELECT statut FROM opportunites WHERE id=?", (position.id,))["statut"] == "ouverte"
    assert db.kv_get("evenementiel_etat")["positions"][M]["sortie_a_reconcilier"]

"""Notifications de transactions exécutées : achat (crypto + montant investi), vente (crypto + montant récupéré +
résultat net après frais), mode SIMULATION / RÉEL ; rien pour une analyse ou un ordre non exécuté ; aucun doublon
(curseur + ordres déjà notifiés, redémarrage compris) ; alertes critiques prioritaires et jamais évincées ; aucun
blocage ni exception côté moteur ; montants seulement en HTTPS ; aucune modification des fills ni du capital."""
from __future__ import annotations

import threading
import time
from decimal import Decimal as D

import pytest

from backend.core.clock import FakeClock
from backend.notify import transactions as tx
from backend.notify.notifier import TRADE_MAX_PER_DAY, Notifier
from backend.storage.db import Database
from tests.test_phase5_separation import make
from tests.test_phase6_plafonds import propose

T0 = 1_770_000_000_000


def db_(tmp_path) -> Database:
    return Database(tmp_path / "engine.db")


def intent(db, iid, side, status="filled", mode="simulation", market="BTC-EUR"):
    db.exec("INSERT INTO intents(id,ts,mode,market,side,order_type,status,client_order_id,updated_ms) "
            "VALUES(?,?,?,?,?,?,?,?,?)", (iid, T0, mode, market, side, "market", status, f"c-{iid}", T0))


def fill(db, fid, iid, side, amount, price, fee_eur, ts=T0, mode="simulation", market="BTC-EUR"):
    db.exec("INSERT INTO fills(id,intent_id,exchange_order_id,ts,market,side,amount,price,fee,fee_currency,fee_eur,"
            "taker,mode) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (fid, iid, "o", ts, market, side, str(amount), str(price), str(fee_eur), "EUR", str(fee_eur), 1, mode))


def start_cursor(db):
    assert tx.collect(db, D(100), T0) == []  # premier passage : curseur posé à la fin de l'historique


def test_buy_and_sell_messages_with_net_result(tmp_path):
    db = db_(tmp_path)
    start_cursor(db)
    intent(db, "i1", "buy")
    fill(db, "f1", "i1", "buy", "0.2", "100", "0.05")  # 20 € + 0,05 € de frais
    [n] = tx.collect(db, D(100), T0 + 1)
    assert n.title == "Nelyqor SIMULATION : achat BTC"
    assert n.body == ("[SIMULATION — argent fictif] Achat BTC : 20,05 € investis (frais 0,05 € compris), "
                      "prix moyen 100,00 €.")
    intent(db, "i2", "sell")
    fill(db, "f2", "i2", "sell", "0.2", "110", "0.06", ts=T0 + 1000)  # 22 € - 0,06 €
    [s] = tx.collect(db, D(100), T0 + 2000)
    assert s.title == "Nelyqor SIMULATION : vente BTC"
    # 21,94 récupérés - 20,05 de coût (frais d'achat compris) = +1,89 € ; 1,89 / 20,05 = +9,4 %
    assert s.body == ("[SIMULATION — argent fictif] Vente BTC : 21,94 € récupérés (frais 0,06 € déduits). "
                      "Résultat net : +1,89 € (+9,4 %), frais d'achat et de vente déduits.")


def test_loss_is_signed(tmp_path):
    db = db_(tmp_path)
    start_cursor(db)
    intent(db, "i1", "buy")
    fill(db, "f1", "i1", "buy", "1", "10", "0.03")
    intent(db, "i2", "sell")
    fill(db, "f2", "i2", "sell", "1", "9", "0.03", ts=T0 + 5)
    out = tx.collect(db, D(100), T0 + 10)
    assert [n.side for n in out] == ["buy", "sell"]
    assert "Résultat net : -1,06 € (-10,6 %)" in out[1].body


def test_partial_fills_one_notification_when_order_done(tmp_path):
    db = db_(tmp_path)
    start_cursor(db)
    intent(db, "i1", "buy", status="partiallyFilled")
    fill(db, "f1", "i1", "buy", "0.1", "100", "0.02")
    assert tx.collect(db, D(100), T0 + 1) == []  # ordre encore en cours : on attend
    fill(db, "f2", "i1", "buy", "0.1", "102", "0.02")
    db.exec("UPDATE intents SET status='filled' WHERE id='i1'")
    [n] = tx.collect(db, D(100), T0 + 2)
    assert "20,24 € investis (frais 0,04 € compris), prix moyen 101,00 €" in n.body
    assert tx.collect(db, D(100), T0 + 3) == []


def test_no_duplicates_across_restart_and_held_orders(tmp_path):
    db = db_(tmp_path)
    start_cursor(db)
    intent(db, "lent", "buy", status="partiallyFilled")
    fill(db, "f1", "lent", "buy", "0.1", "100", "0.02")
    intent(db, "vite", "buy", market="ETH-EUR")
    fill(db, "f2", "vite", "buy", "1", "10", "0.01", market="ETH-EUR")
    assert [n.asset for n in tx.collect(db, D(100), T0 + 1)] == ["ETH"]
    for k in range(3):  # le curseur reste avant l'ordre lent, mais l'ordre rapide n'est jamais renvoyé
        assert tx.collect(db, D(100), T0 + 2 + k) == []
    db.close()
    db2 = db_(tmp_path)  # redémarrage du moteur
    assert tx.collect(db2, D(100), T0 + 10) == []
    db2.exec("UPDATE intents SET status='canceled' WHERE id='lent'")  # annulé après exécution partielle
    [n] = tx.collect(db2, D(100), T0 + 11)
    assert n.asset == "BTC" and "10,02 € investis" in n.body


def test_history_is_never_sent_on_first_start(tmp_path):
    db = db_(tmp_path)
    for i in range(5):
        intent(db, f"h{i}", "buy")
        fill(db, f"hf{i}", f"h{i}", "buy", "0.01", "100", "0.01")
    assert tx.collect(db, D(100), T0) == []
    assert tx.collect(db, D(100), T0 + 1) == []


def test_analyses_and_unexecuted_orders_never_notify(tmp_path):
    db = db_(tmp_path)
    start_cursor(db)
    intent(db, "v", "buy", status="VETOED")  # signal refusé : aucun fill
    intent(db, "c", "buy", status="canceled")  # ordre annulé sans exécution
    db.exec("INSERT INTO decisions(id,ts,mode,market,strategy,action,accepted,reasons,details) "
            "VALUES('d',1,'simulation','BTC-EUR','s','acheter',0,'[]','{}')")  # signal analysé, refusé
    assert tx.collect(db, D(100), T0 + 1) == []


def test_real_mode_label_and_privacy_settings(tmp_path):
    db = db_(tmp_path)
    start_cursor(db)
    intent(db, "r", "buy", mode="real")
    fill(db, "rf", "r", "buy", "0.1", "100", "0.03", mode="real")
    [n] = tx.collect(db, D(100), T0 + 1)
    assert n.title == "Nelyqor REEL : achat BTC" and n.body.startswith("[ARGENT RÉEL] Achat BTC")
    intent(db, "s", "buy")
    fill(db, "sf", "s", "buy", "0.1", "100", "0.03")
    [m] = tx.collect(db, D(100), T0 + 2, detail="sans_montants")
    assert "€" not in m.body and "BTC" in m.body
    intent(db, "o", "buy")
    fill(db, "of", "o", "buy", "0.1", "100", "0.03")
    assert tx.collect(db, D(100), T0 + 3, detail="off") == []
    assert tx.collect(db, D(100), T0 + 4) == []  # « off » avance le curseur : pas de rafale plus tard
    for forbidden in ("100,00 € de capital", "solde", "c-", "o\n"):
        assert forbidden not in n.body


def test_collect_does_not_modify_fills_or_capital(tmp_path):
    db = db_(tmp_path)
    start_cursor(db)
    intent(db, "i1", "buy")
    fill(db, "f1", "i1", "buy", "0.2", "100", "0.05")
    before = [dict(r) for r in db.q("SELECT * FROM fills")], [dict(r) for r in db.q("SELECT * FROM intents")]
    tx.collect(db, D(100), T0 + 1)
    assert ([dict(r) for r in db.q("SELECT * FROM fills")], [dict(r) for r in db.q("SELECT * FROM intents")]) == before


# ------------------------------------------------------------------ notificateur
class Capture(Notifier):
    def __init__(self, db, **kw):
        super().__init__(db, lambda: T0, ntfy_url="https://ntfy.example/sujet", **kw)
        self.out: list[tuple[str, str]] = []

    def _ntfy(self, kind, message):
        self.out.append(("alerte", kind))
        return True

    def _ntfy_trade(self, notice):
        self.out.append(("transaction", notice.key))
        return True


def notice(i, mode="simulation"):
    return tx.TradeNotice(f"transaction-{mode}-{i}", mode, "buy", "BTC", "Nelyqor SIMULATION : achat BTC", "x")


def test_trades_have_their_own_quota_and_never_consume_critical_one(tmp_path):
    n = Capture(db_(tmp_path), max_per_day=3)
    for i in range(10):
        assert n.notify_trade(notice(i))
    assert n.notify("incident", "panne")  # quota critique intact malgré 10 transactions
    assert ("alerte", "incident") in n.out
    assert not n.notify_trade(notice(0))  # doublon refusé
    assert TRADE_MAX_PER_DAY >= 100


def test_critical_alerts_are_never_evicted_by_trade_bursts(tmp_path):
    n = Capture(db_(tmp_path), background=True, max_per_day=1000)
    gate = threading.Event()
    n._ntfy_trade = lambda notice: gate.wait(30)  # canal bloqué
    for i in range(300):
        n.notify_trade(notice(i))
    accepted = []
    for i in range(40):
        accepted.append(n.notify("incident", f"m{i}", dedup_key=f"k{i}"))
    sent_alerts = [r["sent"] for r in n.db.q("SELECT sent FROM notifications WHERE kind='incident'")]
    assert all(sent_alerts) and len(sent_alerts) == 40  # toutes les alertes ont une place dans la file
    gate.set()
    assert n.flush(30)


def test_alerts_are_sent_before_queued_trades(tmp_path):
    n = Capture(db_(tmp_path), background=True)
    gate = threading.Event()
    first = threading.Event()
    order: list[str] = []

    def slow_trade(notice):
        order.append(notice.key)
        first.set()
        gate.wait(10)
        return True
    n._ntfy_trade = slow_trade
    n._ntfy = lambda kind, msg: order.append(kind) or True
    n.notify_trade(notice(0))
    first.wait(5)  # le fil d'envoi est occupé par la 1re transaction
    for i in range(1, 4):
        n.notify_trade(notice(i))
    n.notify("securite", "alerte")
    gate.set()
    assert n.flush(10)
    assert order[:2] == ["transaction-simulation-0", "securite"]


def test_trade_send_failure_never_raises_nor_blocks(tmp_path):
    n = Notifier(db_(tmp_path), lambda: T0, ntfy_url="https://127.0.0.1:9/inexistant")  # envoi impossible
    t0 = time.monotonic()
    assert n.notify_trade(notice(1)) is False
    assert time.monotonic() - t0 < 15
    n2 = Notifier(db_(tmp_path / "b"), lambda: T0, ntfy_url="https://x", background=True)
    n2._ntfy_trade = lambda notice: (_ for _ in ()).throw(RuntimeError("panne"))
    t0 = time.monotonic()
    assert n2.notify_trade(notice(2))
    assert time.monotonic() - t0 < 0.5 and n2.flush(5)


def test_amounts_never_sent_without_https(tmp_path, monkeypatch):
    called = []
    monkeypatch.setattr("httpx.post", lambda *a, **k: called.append(a) or type("R", (), {"status_code": 200})())
    n = Notifier(db_(tmp_path), lambda: T0, ntfy_url="http://ntfy.example/sujet")
    assert n._ntfy_trade(notice(1)) is False and called == []


def test_ntfy_headers_identify_mode(tmp_path, monkeypatch):
    seen = []

    def post(url, content, timeout, headers):
        seen.append((content.decode(), headers))
        return type("R", (), {"status_code": 200})()
    monkeypatch.setattr("httpx.post", post)
    n = Notifier(db_(tmp_path), lambda: T0, ntfy_url="https://ntfy.example/sujet")
    assert n._ntfy_trade(tx.TradeNotice("k", "real", "sell", "ETH", "Nelyqor REEL : vente ETH", "[ARGENT RÉEL] x"))
    assert n._ntfy_trade(notice(2))
    (_, hr), (_, hs) = seen
    assert hr["Title"] == "Nelyqor REEL : vente ETH" and hr["Priority"] == "high"
    assert hs["Priority"] == "default" and "test_tube" in hs["Tags"]


# ------------------------------------------------------------------ moteur de bout en bout (simulation papier)
@pytest.mark.asyncio
async def test_engine_end_to_end_paper_buy_then_sell(tmp_path):
    clock = FakeClock(T0)
    eng, db = make(tmp_path, clock)
    got: list[tx.TradeNotice] = []
    eng.notifier.notify_trade = lambda n: got.append(n) or True  # type: ignore[method-assign]
    await eng.step()  # 1er cycle : analyses seulement, curseur posé
    await eng.step()
    assert got == []
    capital_before = eng._ledger("simulation").value_eur(eng.prices_eur())
    propose(eng, D(20), order="market")
    await eng.decide()
    await eng.step()
    buys = [n for n in got if n.side == "buy"]
    assert buys and all(n.mode == "simulation" and "investis" in n.body for n in buys)
    n_after_buy = len(got)
    await eng.step()
    await eng.step()
    assert len(got) == n_after_buy  # aucun doublon d'un cycle à l'autre
    mk = buys[0].asset + "-EUR"
    st = eng.states[mk]
    await eng._protective_exit(eng.paper_exec, mk, st, "liquidation_manuelle", "liquidation", D(0), D(0), D(0))
    await eng.step()
    sells = [n for n in got if n.side == "sell"]
    assert len(sells) == 1 and sells[0].asset == buys[0].asset
    assert "récupérés" in sells[0].body and "Résultat net : " in sells[0].body
    assert "non calculable" not in sells[0].body
    # la notification ne change rien à la comptabilité : rejeu identique avec ou sans elle
    led = eng._ledger("simulation")
    assert led.s.initial_value_eur == D(100) and capital_before == D(100)


@pytest.mark.asyncio
async def test_engine_never_fails_when_notification_layer_breaks(tmp_path, monkeypatch):
    clock = FakeClock(T0)
    eng, db = make(tmp_path, clock)
    monkeypatch.setattr("backend.runner.collect_trade_notices",
                        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("base illisible")))
    await eng.step()  # aucune exception propagée
    eng.notify_transactions()


def test_compose_passes_setting_and_incidents_exclude_transactions():
    src = open("compose.yaml").read()
    assert "NELYQOR_NTFY_TRANSACTIONS: ${NELYQOR_NTFY_TRANSACTIONS:-details}" in src
    assert src.count("NELYQOR_REAL_TRADING_ALLOWED: ${NELYQOR_REAL_TRADING_ALLOWED:-false}") == 2
    assert "kind<>'transaction'" in open("backend/api/app.py").read()
    assert "kind<>'transaction'" in open("backend/storage/channels.py").read()


def test_setting_values(monkeypatch):
    for v, exp in (("details", "details"), ("SANS_MONTANTS", "sans_montants"), ("off", "off"), ("n'importe", "details")):
        monkeypatch.setenv("NELYQOR_NTFY_TRANSACTIONS", v)
        assert tx.setting() == exp

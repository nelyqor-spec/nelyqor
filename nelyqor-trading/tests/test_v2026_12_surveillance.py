"""Version officielle 2026.12 — moteur PRINCIPAL : un stop franchi détecté par l'analyse à la seconde (carnet
WebSocket horodaté) réveille AUSSITÔT la boucle principale (au lieu d'attendre jusqu'à 5 s) ; une position nouvelle est
suivie par le WebSocket sans attendre la resélection décennale ; rien d'autre ne change (aucun ordre passé ici)."""
from __future__ import annotations

import asyncio
import time
from decimal import Decimal as D
from types import SimpleNamespace

from backend.market_data.models import OrderBook
from backend.portfolio.decision import HeldPosition
from tests.test_patch14_radar_hf import T0, FakeClock, make_engine


def _feed(bid: str, ask: str, recu: int = T0) -> SimpleNamespace:
    book = OrderBook("BTC-EUR")
    book.bids, book.asks = {D(bid): D(5)}, {D(ask): D(5)}
    mf = SimpleNamespace(book=book, resync_pending=False, last_received_ms=recu, last_exchange_ms=recu - 40)
    return SimpleNamespace(markets={"BTC-EUR": mf}, stats=SimpleNamespace(latencies_ms=[40]))


async def test_stop_franchi_reveille_la_boucle_principale_dans_la_seconde(tmp_path):
    eng, _ = make_engine(tmp_path, FakeClock(T0))
    pos = HeldPosition("BTC-EUR", D("0.1"), D(110), T0 - 60_000, "tendance", D(101))
    eng.held_positions = lambda mode: {"BTC-EUR": pos} if mode == "simulation" else {}
    eng.ws_feed = _feed("102", "102.1")
    attente = asyncio.create_task(eng.attendre_cycle(5))
    await asyncio.sleep(0)
    await eng.hf_seconde()                                   # au-dessus du stop : aucun réveil
    assert not getattr(eng, "_remplis_hors_cycle", False) and not attente.done()
    eng.ws_feed = _feed("100", "100.1", T0 + 900)                      # le carnet WS passe SOUS le stop
    t0 = time.monotonic()
    await eng.hf_seconde()
    assert await attente is True and time.monotonic() - t0 < 1.0
    assert eng._remplis_hors_cycle is True and eng.reveils == 1   # revue des positions au cycle immédiat


async def test_attente_normale_sans_reveil():
    eng = SimpleNamespace()
    from backend.runner import Engine
    t0 = time.monotonic()
    assert await Engine.attendre_cycle(eng, 0.2) is False and time.monotonic() - t0 >= 0.19


async def test_position_nouvelle_suivie_sans_attendre_la_reselection(tmp_path):
    clock = FakeClock(T0)
    eng, _ = make_engine(tmp_path, clock)
    sel: list[list[str]] = []
    eng.ws_feed = SimpleNamespace(markets={}, set_markets=lambda ms: sel.append(list(ms)) and False,
                                  feed_alive=lambda now: True)
    eng.held_positions = lambda mode: {}
    eng.update_ws_markets(force=True)
    n = len(sel)
    clock.advance(30_000)
    eng.update_ws_markets()                                  # rien de nouveau : pas de resélection avant 10 min
    assert len(sel) == n
    eng.held_positions = lambda mode: {"SOL-EUR": None} if mode == "simulation" else {}
    clock.advance(1_000)
    eng.update_ws_markets()                                  # achat du cycle : suivi aussitôt
    assert len(sel) == n + 1 and sel[-1][0] == "SOL-EUR"

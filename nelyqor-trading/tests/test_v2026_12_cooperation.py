"""Version 2026.12 — plusieurs stratégies VALIDÉES coopèrent dans le moteur principal sur UN SEUL capital :
un registre, une trésorerie décrémentée après chaque engagement, aucun double comptage."""
from __future__ import annotations

from decimal import Decimal as D
from typing import Any

from backend.core.clock import FakeClock
from backend.portfolio.decision import Proposal
from tests.test_resilience import make_engine


async def test_deux_strategies_partagent_le_meme_capital_sans_double_comptage(tmp_path):
    clock = FakeClock(1_770_000_000_000)
    eng, db = make_engine(tmp_path, clock)
    await eng.step()
    vus: list[tuple[str, float]] = []
    strat = {"BTC-EUR": "momentum", "ETH-EUR": "trend"}       # deux stratégies différentes, chacune veut 30 € (≤ 35 % par position)

    def evaluer(m, st, df, equity, available, exposure, held, depth, **k: Any) -> list[Proposal]:
        vus.append((m.market, float(available)))
        montant = min(D(30), (available * D("0.9")).quantize(D("0.01")))
        return [Proposal(m.market, "acheter", strat[m.market], amount_quote=montant, edge=0.01,
                         details={"t_statistique": 3.0, "stop": float(st.best_bid) * 0.95})]

    eng.decider.evaluate_entry = evaluer             # type: ignore[method-assign]
    clock.advance(61_000)
    await eng.refresh_tickers()
    await eng.decide()
    fills = db.q("SELECT market, amount, price, fee_eur FROM fills WHERE mode='simulation' AND side='buy'")
    assert {f["market"] for f in fills} <= set(strat)
    engage = sum(D(f["amount"]) * D(f["price"]) + D(f["fee_eur"] or 0) for f in fills)
    # classement commun, puis la 2e stratégie est RÉÉVALUÉE sur la trésorerie RESTANTE (jamais sur les 30 € déjà engagés)
    assert len(vus) >= 3 and vus[-1][1] < vus[0][1] - 25, vus
    assert engage <= D(str(vus[0][1])) + D("0.01")                # jamais plus que la trésorerie de départ
    await eng.step()
    snap = db.one("SELECT cash_eur, positions_eur, equity_eur FROM equity_snapshots WHERE mode='simulation' "
                  "ORDER BY ts DESC LIMIT 1")
    # une seule comptabilité : trésorerie + positions = valeur (aucun capital compté deux fois)
    assert abs(D(snap["cash_eur"]) + D(snap["positions_eur"]) - D(snap["equity_eur"])) < D("0.02")
    assert D(snap["cash_eur"]) >= 0
    dec = db.q("SELECT details FROM decisions WHERE hypothetical=0 AND action='acheter'")
    assert len(dec) == 2 and len(fills) == 2                    # les deux stratégies ont coopéré

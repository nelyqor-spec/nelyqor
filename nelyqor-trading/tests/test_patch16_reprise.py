"""PATCH 16 — reprise après crash, de bout en bout : achat par le pipeline normal (classement compris), arrêt brutal,
redémarrage sur la même base. Positions, trésorerie, stop et protection identiques ; aucun achat en double ; méta perdue
-> stop reconstitué FIGÉ et protection posée, jamais abaissée lors des cycles suivants."""
from __future__ import annotations

from decimal import Decimal as D
from typing import Any

from backend.core.clock import FakeClock
from backend.portfolio.decision import Proposal
from tests.test_resilience import make_engine


def _acheteur(eng: Any) -> None:
    def evaluer(m, st, df, equity, available, exposure, held, depth, **k: Any) -> list[Proposal]:
        if m.market != "ETH-EUR" or held is not None:
            return [Proposal(m.market, "attendre", "-", reasons=["test"])]
        return [Proposal(m.market, "acheter", "momentum", amount_quote=D(30), edge=0.01,
                         details={"t_statistique": 3.0, "stop": float(st.best_bid) * 0.95})]
    eng.decider.evaluate_entry = evaluer


async def _etat(eng, db):
    led = eng._ledger("simulation")
    return (led.s.cash["EUR"], {m: h.qty for m, h in eng.held_positions("simulation").items()},
            db.one("SELECT COUNT(*) n FROM fills")["n"])


async def test_crash_apres_achat_puis_reprise_identique(tmp_path):
    clock = FakeClock(1_770_000_000_000)
    eng, db = make_engine(tmp_path, clock)
    await eng.step()
    _acheteur(eng)
    clock.advance(61_000)
    await eng.step()                                   # achat + protection immédiate
    avant = await _etat(eng, db)
    stop_avant = D(db.kv_get("position_meta_simulation")["ETH-EUR"]["stop"])
    assert "ETH-EUR" in avant[1] and avant[2] == 1     # un seul achat ; le stop n'est pas exécuté
    db.close()                                         # arrêt brutal : aucun nettoyage
    clock.advance(30_000)
    eng2, db2 = make_engine(tmp_path, clock)
    _acheteur(eng2)
    await eng2.step()
    apres = await _etat(eng2, db2)
    assert apres == avant                              # trésorerie, quantités, exécutions : aucun doublon
    assert eng2.held_positions("simulation")["ETH-EUR"].stop == stop_avant
    prot = db2.kv_get("protections_simulation")["ETH-EUR"]
    assert prot["protege"] and D(prot["declencheur"]) >= stop_avant


async def test_crash_avec_meta_perdue_stop_reconstitue_jamais_abaisse(tmp_path):
    clock = FakeClock(1_770_000_000_000)
    eng, db = make_engine(tmp_path, clock)
    await eng.step()
    _acheteur(eng)
    clock.advance(61_000)
    await eng.step()
    db.kv_set("position_meta_simulation", {}, clock.now_ms())   # crash entre l'achat et l'écriture de la méta
    db.close()
    eng2, db2 = make_engine(tmp_path, clock)
    await eng2.step()
    s1 = eng2.held_positions("simulation")["ETH-EUR"].stop
    assert s1 > 0 and db2.kv_get("protections_simulation")["ETH-EUR"]["protege"]
    declencheur = D(db2.kv_get("protections_simulation")["ETH-EUR"]["declencheur"])
    for _ in range(3):                                 # cours en baisse lente : l'ancien calcul abaissait le stop
        eng2.rest.df = eng2.rest.df * 0.995
        clock.advance(61_000)
        await eng2.step()
        assert eng2.held_positions("simulation").get("ETH-EUR") is None or \
            eng2.held_positions("simulation")["ETH-EUR"].stop == s1
        p = db2.kv_get("protections_simulation").get("ETH-EUR")
        if p and p.get("declencheur"):
            assert D(p["declencheur"]) >= declencheur  # la protection de l'échange n'est jamais abaissée

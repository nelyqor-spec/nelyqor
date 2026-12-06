"""PATCH 18 — P0 : blocage des nouveaux achats (le robot vend, mais n'achète plus).

Cause démontrée dans le code : une erreur LIMITÉE (la gestion d'UNE position, l'analyse d'UN marché, la relecture des
bougies du seul marché encore en retard) faisait échouer le cycle de décision ENTIER. Les ventes continuaient (stops
évalués à chaque lecture des carnets, sorties des autres positions), mais `decide` n'était plus jamais appelé : aucun
achat, nulle part, sans motif de refus visible. Après 5 échecs consécutifs, le Guardian se mettait en pause.

Ces tests vérifient :
- une erreur isolée ne bloque plus la décision des autres marchés ; elle reste signalée (jamais masquée) ;
- une panne GÉNÉRALE (toutes les positions en échec) garde le comportement prudent d'origine ;
- un cycle complet d'achat puis de vente en simulation isolée : décision, classement, Guardian, exécution, protection,
  journal, historique affiché (résultat net exact après frais).
Aucun seuil financier n'est modifié ; aucun achat n'est forcé dans un portefeuille réel ou de production.
"""
from __future__ import annotations

from decimal import Decimal as D
from typing import Any

import pytest

from backend.api import historique as H
from backend.core.clock import FakeClock
from backend.execution.engine import OrderRequest
from backend.market_data.bitvavo_rest import BitvavoError
from backend.portfolio.decision import Proposal
from tests.test_resilience import make_engine


async def _engine_avec_position(tmp_path: Any, marche: str = "BTC-EUR") -> tuple[Any, Any, FakeClock]:
    clock = FakeClock(1_770_000_000_000)
    eng, db = make_engine(tmp_path, clock)
    await eng.step()
    st = eng.states[marche]
    r = await eng.exec.submit(OrderRequest(marche, "buy", "market", amount_quote=D(20),
                                           check=eng._check(st, "buy", D(20), True, D(100), D(100), D(20),
                                                            "simulation")), D(100))
    assert r.accepted
    return eng, db, clock


def _proposition_achat(marches: set[str], appels: list[str]) -> Any:
    def evaluer(m: Any, st: Any, df: Any, equity: Any, available: Any, exposure: Any, held: Any, depth: Any,
                **k: Any) -> list[Proposal]:
        appels.append(m.market)
        if m.market not in marches:
            return [Proposal(m.market, "attendre", "-", reasons=["aucun signal d'entrée"])]
        return [Proposal(m.market, "acheter", "momentum", amount_quote=D(15), edge=0.01,
                         details={"t_statistique": 3.0, "stop": float(st.best_bid) * 0.95})]
    return evaluer


async def test_une_position_en_erreur_ne_bloque_plus_les_achats_ailleurs(tmp_path, monkeypatch):
    eng, db, clock = await _engine_avec_position(tmp_path)
    appels: list[str] = []
    eng.decider.evaluate_entry = _proposition_achat({"ETH-EUR", "BTC-EUR"}, appels)  # type: ignore[method-assign]
    orig = eng._manage_one

    async def gestion(ex: Any, mk: str, *a: Any, **k: Any) -> bool:
        if mk == "BTC-EUR":
            raise ValueError("réponse inattendue pour cette seule position")
        return await orig(ex, mk, *a, **k)

    monkeypatch.setattr(eng, "_manage_one", gestion)
    n0 = eng.cycles_decision
    clock.advance(61_000)
    await eng.step()                                         # avant : ValueError, decide jamais appelé
    assert eng.cycles_decision == n0 + 1
    assert "ETH-EUR" in appels
    achats = [r["market"] for r in db.q("SELECT market FROM fills WHERE mode='simulation' AND side='buy'")]
    assert achats.count("ETH-EUR") == 1                      # achat ailleurs : effectué par le pipeline normal
    assert achats.count("BTC-EUR") == 1                      # aucun achat sur le marché dont la position est en échec
    rows = {r["market"]: r for r in db.kv_get("scanner")["rows"]}
    assert not rows["BTC-EUR"]["eligible"]
    assert any("gestion de la position en échec" in x for x in rows["BTC-EUR"]["reasons"])
    # jamais masqué : position signalée non protégée, notifiée, erreur publiée dans le battement de cœur
    assert db.kv_get("protections_simulation")["BTC-EUR"]["protege"] is False
    assert db.one("SELECT COUNT(*) n FROM notifications WHERE kind='arret_protection'")["n"] >= 1
    hb = db.kv_get("engine_heartbeat")
    assert hb["erreurs_isolees"]["positions"] == ["simulation:BTC-EUR"]
    assert hb["cycles_decision"] == eng.cycles_decision and hb["dernier_decide_ms"] == clock.now_ms()


async def test_panne_generale_des_positions_comportement_prudent_inchange(tmp_path, monkeypatch):
    eng, db, clock = await _engine_avec_position(tmp_path)
    st = eng.states["ETH-EUR"]
    assert (await eng.exec.submit(OrderRequest("ETH-EUR", "buy", "market", amount_quote=D(20),
                                               check=eng._check(st, "buy", D(20), True, D(100), D(80), D(40),
                                                                "simulation")), D(80))).accepted

    async def toujours(*a: Any, **k: Any) -> bool:
        raise RuntimeError("panne générale")

    monkeypatch.setattr(eng, "_manage_one", toujours)
    n0 = eng.cycles_decision
    clock.advance(61_000)
    with pytest.raises(RuntimeError):
        await eng.step()
    assert eng.cycles_decision == n0                         # aucune nouvelle entrée pendant une panne générale


async def test_analyse_en_echec_sur_un_marche_les_autres_sont_decides(tmp_path):
    clock = FakeClock(1_770_000_000_000)
    eng, db = make_engine(tmp_path, clock)
    await eng.step()
    appels: list[str] = []
    base = _proposition_achat({"ETH-EUR"}, appels)

    def evaluer(m: Any, *a: Any, **k: Any) -> list[Proposal]:
        if m.market == "BTC-EUR":
            raise FloatingPointError("donnée dégénérée")
        return base(m, *a, **k)

    eng.decider.evaluate_entry = evaluer                     # type: ignore[method-assign]
    clock.advance(61_000)
    await eng.step()                                         # avant : FloatingPointError, aucun achat nulle part
    assert [r["market"] for r in db.q("SELECT market FROM fills WHERE side='buy'")] == ["ETH-EUR"]
    rows = {r["market"]: r for r in db.kv_get("scanner")["rows"]}
    assert not rows["BTC-EUR"]["eligible"] and "propositions" not in rows["BTC-EUR"]
    assert any("analyse impossible ce cycle (FloatingPointError)" in x for x in rows["BTC-EUR"]["reasons"])
    assert db.kv_get("engine_heartbeat")["erreurs_isolees"]["analyse"] == ["BTC-EUR"]


async def test_bougies_du_seul_marche_en_retard_en_echec_la_decision_continue(tmp_path, monkeypatch):
    clock = FakeClock(1_770_000_000_000)
    eng, db = make_engine(tmp_path, clock)
    await eng.step()
    appels: list[str] = []
    eng.decider.evaluate_entry = _proposition_achat({"ETH-EUR"}, appels)  # type: ignore[method-assign]
    vraie = eng.rest.candles

    async def bougies(market: str, *a: Any, **k: Any) -> Any:
        if market == "BTC-EUR":
            raise BitvavoError(404, 205, "market not found (marché suspendu)")
        return await vraie(market, *a, **k)

    monkeypatch.setattr(eng.rest, "candles", bougies)
    eng.candles["BTC-EUR"] = eng.candles["BTC-EUR"].iloc[:-3]   # BTC seul en retard -> seul marché à relire
    n0 = eng.cycles_decision
    clock.advance(61_000)
    await eng.step()                                         # avant : l'unique échec faisait échouer tout le cycle
    assert eng.cycles_decision == n0 + 1
    rows = {r["market"]: r for r in db.kv_get("scanner")["rows"]}
    assert any("bougies horaires en retard" in x for x in rows["BTC-EUR"]["reasons"])   # jamais décidé sur du retard
    assert "BTC-EUR" not in appels and "ETH-EUR" in appels
    assert eng.erreurs_bougies >= 1


async def test_cycle_complet_achat_puis_vente_en_simulation_isolee(tmp_path, monkeypatch):
    """Achat par `decide` (classement, Guardian, exécution papier), protection posée, vente par `manage_positions`
    (invalidation de la thèse), journal comptable et historique affiché : résultat net = recette − coût − frais."""
    clock = FakeClock(1_770_000_000_000)
    eng, db = make_engine(tmp_path, clock)
    await eng.step()
    appels: list[str] = []
    eng.decider.evaluate_entry = _proposition_achat({"ETH-EUR"}, appels)  # type: ignore[method-assign]
    clock.advance(61_000)
    await eng.step()
    achat = db.one("SELECT * FROM fills WHERE mode='simulation' AND side='buy'")
    assert achat is not None and achat["market"] == "ETH-EUR"
    dec = db.one("SELECT accepted, reasons FROM decisions WHERE hypothetical=0 AND action='acheter'")
    assert dec["accepted"] == 1
    held = eng.held_positions("simulation")
    assert "ETH-EUR" in held and held["ETH-EUR"].stop > 0
    prot = db.kv_get("protections_simulation")["ETH-EUR"]
    assert prot["protege"] is True                           # protection posée immédiatement après l'achat

    eng.decider.evaluate_entry = _proposition_achat(set(), appels)       # type: ignore[method-assign]

    def sortie(m: Any, st: Any, df: Any, pos: Any, **k: Any) -> Proposal:
        return Proposal(m.market, "vendre", pos.strategy, amount_base=m.round_amount(pos.qty),
                        reasons=["invalidation de la thèse"])

    monkeypatch.setattr(eng.decider, "evaluate_exit", sortie)
    eng.rest.df.iloc[-1, eng.rest.df.columns.get_loc("close")] *= 1.001   # carnet qui vit (sinon : flux « figé »)
    clock.advance(61_000)
    await eng.step()
    raisons = [r["reasons"] for r in db.q("SELECT reasons FROM decisions WHERE action='vendre'")]
    assert raisons, "aucune décision de vente"
    assert "ETH-EUR" not in eng.held_positions("simulation")
    vente = db.one("SELECT * FROM fills WHERE mode='simulation' AND side='sell' AND market='ETH-EUR'")
    assert vente is not None
    # historique affiché = journal comptable, au centime
    pos = [p for p in H.principal(db, "simulation") if p["marche"] == "ETH-EUR"]
    assert len(pos) == 1 and pos[0]["statut"] == "vendu"
    cout = D(achat["amount"]) * D(achat["price"]) + D(achat["fee_eur"])
    net = D(vente["amount"]) * D(vente["price"]) - D(vente["fee_eur"]) - cout
    assert abs(D(pos[0]["resultat_net_eur"]) - net) < D("0.0001")
    led = eng._ledger("simulation")
    assert abs(led.s.cash["EUR"] - (D(100) + net)) < D("0.0001")      # capital réellement disponible de nouveau
    assert H.bilan([pos[0]])["clotures"] == 1
    hb = db.kv_get("engine_heartbeat")
    assert hb["cycles_decision"] >= 2 and hb["erreurs_isolees"] == {"positions": [], "analyse": []}


def test_panne_generale_distinguee_d_une_erreur_de_marche():
    import httpx

    from backend.runner import erreur_generale
    assert erreur_generale(httpx.ConnectError("coupé")) and erreur_generale(httpx.ReadTimeout("lent"))
    assert erreur_generale(BitvavoError(429, None, "trop de requêtes")) and erreur_generale(BitvavoError(503, None, ""))
    assert erreur_generale(BitvavoError(403, 105, "banni temporairement"))
    assert not erreur_generale(BitvavoError(404, 205, "market not found"))
    assert not erreur_generale(ValueError("réponse inattendue"))


async def test_analyse_longue_les_prix_sont_relus_avant_les_achats(tmp_path):
    """Analyse de tous les marchés plus longue que le seuil de fraîcheur (15 s) : avant, CHAQUE achat trouvé était refusé
    (« donnée périmée ») ; les carnets sont maintenant relus juste avant de soumettre. Seuil du Guardian inchangé."""
    clock = FakeClock(1_770_000_000_000)
    eng, db = make_engine(tmp_path, clock)
    await eng.step()
    assert eng.limits.max_stale_ms == 15_000
    base = _proposition_achat({"BTC-EUR", "ETH-EUR"}, [])

    def lente(m: Any, *a: Any, **k: Any) -> list[Proposal]:
        clock.advance(10_000)                                # 10 s d'analyse par marché (serveur chargé)
        return base(m, *a, **k)

    eng.decider.evaluate_entry = lente                       # type: ignore[method-assign]
    clock.advance(61_000)
    await eng.refresh_tickers()
    await eng.decide()
    rows = db.q("SELECT market, accepted, reasons FROM decisions WHERE hypothetical=0 AND action='acheter'")
    assert len(rows) == 2 and all(r["accepted"] == 1 for r in rows), [dict(r) for r in rows]
    assert eng.duree_decide_ms >= 0


async def test_relecture_des_prix_en_echec_aucun_achat_sur_donnees_perimees(tmp_path):
    clock = FakeClock(1_770_000_000_000)
    eng, db = make_engine(tmp_path, clock)
    await eng.step()
    base = _proposition_achat({"BTC-EUR"}, [])

    def lente(m: Any, *a: Any, **k: Any) -> list[Proposal]:
        clock.advance(20_000)
        eng.rest.fail = True                                 # Bitvavo injoignable pendant l'analyse
        return base(m, *a, **k)

    eng.decider.evaluate_entry = lente                       # type: ignore[method-assign]
    clock.advance(61_000)
    await eng.refresh_tickers()
    await eng.decide()
    rows = db.q("SELECT accepted, reasons FROM decisions WHERE hypothetical=0 AND action='acheter'")
    assert rows and all(r["accepted"] == 0 for r in rows)
    assert all("donnée périmée" in r["reasons"] for r in rows)
    assert db.one("SELECT COUNT(*) n FROM fills WHERE side='buy'")["n"] == 0

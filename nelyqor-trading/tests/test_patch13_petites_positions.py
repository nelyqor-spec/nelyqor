"""PATCH 13 — petites positions : chute sous le minimum avant l'exécution du stop, glissement, vente partielle laissant
moins de 5 €, reste négligeable, refus et panne réseau, redémarrage. Base de TEST isolée (simulateur papier) ; aucune
transaction réelle. Hypothèse PRUDENTE du simulateur : un stop déclenché sous le minimum n'est pas exécuté (comportement
de Bitvavo non documenté)."""
from __future__ import annotations

import json
from decimal import Decimal as D
from types import SimpleNamespace
from typing import Any

from backend.core.clock import FakeClock
from backend.execution.engine import OrderRequest
from backend.runner import SORTIE_REFUSEE_GARDE_MS, etat_petite_position
from tests.test_resilience import make_engine

T = 1_770_000_000_000


async def _position(tmp_path, montant: str, prix: float = 50000.0, stop: float = 46000.0, taille_bid: str = "2"):
    clock = FakeClock(T)
    eng, db = make_engine(tmp_path, clock)
    eng.rest.markets_raw = eng.rest.markets_raw[:1]                     # BTC-EUR seul (min 5 € / 0,0001 BTC)
    base = eng.rest.df.copy()
    eng.rest.df = base * (prix / float(base["close"].iloc[-1]))
    carnet = {"bid": None, "taille": taille_bid}
    rest = eng.rest

    async def book() -> list[dict[str, Any]]:
        p = carnet["bid"] or rest._px()
        return [{"market": "BTC-EUR", "bid": f"{p:.2f}", "bidSize": carnet["taille"], "ask": f"{p * 1.0002:.2f}",
                 "askSize": "2", "timestamp": clock.now_ms()}]
    rest.ticker_book = book
    await eng.step()
    st = eng.states["BTC-EUR"]
    r = await eng.exec.submit(OrderRequest("BTC-EUR", "buy", "market", amount_quote=D(montant),
                                           check=eng._check(st, "buy", D(montant), True, D(100), D(100), D(montant),
                                                            "simulation")), D(100))
    assert r.accepted
    eng._kv_set("position_meta_simulation", {"BTC-EUR": {"strategy": "x", "stop": str(stop), "entry_ts": T}}, "simulation")
    clock.advance(61_000)
    await eng.step()                                                    # stop posé et confirmé
    assert db.kv_get("protections_simulation")["BTC-EUR"]["protege"]
    return eng, db, clock, carnet


async def _chute(eng, clock, carnet, prix: float) -> None:
    carnet["bid"] = prix
    eng.rest.df = eng.rest.df * (prix / float(eng.rest.df["close"].iloc[-1]))
    clock.advance(61_000)
    await eng.step()


def _etat(db) -> dict:
    return db.kv_get("protections_simulation").get("BTC-EUR") or {}


def _ventes(db) -> int:
    return db.one("SELECT COUNT(*) n FROM fills WHERE side='sell'")["n"]


def _achats(db) -> int:
    return db.one("SELECT COUNT(*) n FROM intents WHERE side='buy'")["n"]


async def _commun_sous_minimum(eng, db, clock, carnet, prix):
    await _chute(eng, clock, carnet, prix)
    e = _etat(db)
    assert eng.held_positions("simulation")                             # jamais « abandonnée » : toujours suivie
    assert not e["protege"] and e["etat"] == "VENTE_IMPOSSIBLE_MINIMUM" and "NON protégée" in e["raison"]
    assert _ventes(db) == 0 and _achats(db) == 1                        # aucune vente fantôme, AUCUN rachat
    n = db.one("SELECT COUNT(*) n FROM notifications WHERE kind='arret_protection'")["n"]
    assert n >= 1                                                       # perte de protection notifiée aussitôt
    for _ in range(3):                                                  # aucun essai répétitif incontrôlé
        clock.advance(61_000)
        await eng.step()
    assert _ventes(db) == 0 and db.one("SELECT COUNT(*) n FROM intents WHERE side='sell' AND order_type='market'")["n"] == 0


async def test_position_6_euros_chute_a_4_50(tmp_path):
    eng, db, clock, carnet = await _position(tmp_path, "6")
    await _commun_sous_minimum(eng, db, clock, carnet, 37500.0)        # ≈ 0,00012 BTC × 37 500 = 4,50 €


async def test_position_10_euros_chute_a_2(tmp_path):
    eng, db, clock, carnet = await _position(tmp_path, "10")
    await _commun_sous_minimum(eng, db, clock, carnet, 10000.0)        # ≈ 0,0002 BTC × 10 000 = 2 €


async def test_stop_declenche_avec_glissement_important(tmp_path):
    eng, db, clock, carnet = await _position(tmp_path, "20")
    await _chute(eng, clock, carnet, 40000.0)                           # stop à 46 000, exécuté vers 40 000 (−13 %)
    assert not eng.held_positions("simulation") and _ventes(db) == 1
    v = db.one("SELECT price, amount, fee_eur FROM fills WHERE side='sell'")
    assert D(v["price"]) < D(46000) and D(v["fee_eur"]) > 0           # glissement réel comptabilisé, frais inclus
    led = eng._ledger("simulation")
    achat = db.one("SELECT price, amount, fee_eur FROM fills WHERE side='buy'")
    attendu = (D(100) - D(achat["price"]) * D(achat["amount"]) - D(achat["fee_eur"])
               + D(v["price"]) * D(v["amount"]) - D(v["fee_eur"]))
    assert abs(led.s.cash["EUR"] - attendu) < D("0.000001") and "BTC-EUR" not in (db.kv_get("protections_simulation") or {})


async def test_vente_partielle_laissant_moins_de_5_euros(tmp_path):
    eng, db, clock, carnet = await _position(tmp_path, "12", taille_bid="0.00015")  # carnet mince : 0,00015 BTC au bid
    await _chute(eng, clock, carnet, 45000.0)
    assert _ventes(db) == 1                                             # exécution PARTIELLE
    h = eng.held_positions("simulation")["BTC-EUR"]
    assert h.qty * D(45000) < D(5)                                      # reste < 5 € : ni vente ni stop possibles
    e = _etat(db)
    assert not e["protege"] and e["etat"] == "VENTE_IMPOSSIBLE_MINIMUM"
    assert _achats(db) == 1                                             # aucun rachat pour atteindre le minimum


def test_reste_negligeable_sans_alerte_et_etats():
    info = SimpleNamespace(min_order_quote=D(5), min_order_base=D("0.0001"))
    st = SimpleNamespace(best_bid=D(50000), info=info)
    ps = SimpleNamespace(state="NONE")
    neg = etat_petite_position(st, D("0.0000002"), ps)                 # 0,01 €
    assert neg["etat"] == "RESIDU_NEGLIGEABLE" and neg["alerte"] is False
    assert etat_petite_position(st, D("0.00009"), ps)["etat"] == "VENTE_IMPOSSIBLE_MINIMUM"  # 4,50 €
    assert etat_petite_position(st, D("0.001"), ps) == {}               # 50 € : état d'origine conservé
    assert etat_petite_position(st, D("0.001"), SimpleNamespace(state="TRIGGERED"))["etat"] == "DECLENCHEE"


async def test_reste_negligeable_non_notifie(tmp_path):
    clock = FakeClock(T)
    eng, db = make_engine(tmp_path, clock)
    eng._publish_protections("simulation", {"X-EUR": {"protege": False, "etat": "RESIDU_NEGLIGEABLE", "alerte": False}})
    assert db.one("SELECT COUNT(*) n FROM notifications WHERE kind='arret_protection'")["n"] == 0
    eng._publish_protections("simulation", {"Y-EUR": {"protege": False, "etat": "VENTE_IMPOSSIBLE_MINIMUM"}})
    assert db.one("SELECT COUNT(*) n FROM notifications WHERE kind='arret_protection'")["n"] == 1


async def test_refus_et_panne_reseau_stop_repose_puis_delai_de_garde(tmp_path):
    eng, db, clock, carnet = await _position(tmp_path, "20")
    st = eng.states["BTC-EUR"]
    orig = eng.exec.submit

    async def panne(req, cash):
        if req.side == "sell" and req.order_type == "market":
            raise ConnectionError("réseau coupé (simulé)")
        return await orig(req, cash)
    eng.exec.submit = panne
    s1, ok1, r1 = await eng._protective_exit(eng.exec, "BTC-EUR", st, "x", "sortie", D(100), D(80), D(46000))
    assert not ok1 and any("stop reposé" in x for x in r1)              # panne APRÈS annulation : stop reposé aussitôt
    stops = lambda: db.one("SELECT COUNT(*) n FROM intents WHERE order_type='stopLoss' AND status='awaitingTrigger'")["n"]  # noqa: E731
    assert stops() == 1
    s2, ok2, r2 = await eng._protective_exit(eng.exec, "BTC-EUR", st, "x", "sortie", D(100), D(80), D(46000))
    assert s2 == "EN_ATTENTE" and stops() == 1                          # pas de nouvelle annulation du stop
    clock.advance(SORTIE_REFUSEE_GARDE_MS + 1)
    eng.exec.submit = orig
    st = eng.states["BTC-EUR"]
    st.ts_received_ms = st.ts_market_ms = clock.now_ms()               # cours frais (le Guardian refuse un cours périmé)
    s3, ok3, r3 = await eng._protective_exit(eng.exec, "BTC-EUR", st, "x", "sortie", D(100), D(80), D(46000))
    assert ok3, (s3, r3)
    assert _ventes(db) == 1                                     # après le délai : une seule vente, pas deux


async def test_vente_refusee_sous_le_minimum_avant_toute_annulation(tmp_path):
    eng, db, clock, carnet = await _position(tmp_path, "6")
    st = eng.states["BTC-EUR"]
    st.best_bid = D(37500)                                              # valeur 4,50 € < 5 €
    s, ok, r = await eng._protective_exit(eng.exec, "BTC-EUR", st, "x", "sortie", D(100), D(94), D(46000))
    assert s == "NON_TENTEE" and not ok and any("minimum" in x for x in r)  # le Guardian refuse AVANT d'annuler
    assert db.one("SELECT COUNT(*) n FROM intents WHERE order_type='stopLoss' AND status='awaitingTrigger'")["n"] == 1


async def test_redemarrage_pendant_une_position_residuelle(tmp_path):
    eng, db, clock, carnet = await _position(tmp_path, "6")
    await _chute(eng, clock, carnet, 37500.0)
    assert _etat(db)["etat"] == "VENTE_IMPOSSIBLE_MINIMUM"
    from backend.runner import Engine
    eng2 = Engine(eng.s, db, eng.rest, clock, state_key=eng.state_key if hasattr(eng, "state_key") else None)
    eng2.start()
    clock.advance(61_000)
    await eng2.step()
    assert eng2.held_positions("simulation") and _etat(db)["etat"] == "VENTE_IMPOSSIBLE_MINIMUM"
    assert _ventes(db) == 0 and _achats(db) == 1
    hist = json.loads(json.dumps(db.kv_get("position_meta_simulation")))
    assert "BTC-EUR" in hist                                            # position et historique conservés


async def test_recuperation_tia_surveillance_vente_integrale_ou_protection_et_redemarrage(tmp_path):
    """Position existante NON protégeable (cas TIA-EUR, reproduit sur un marché de test) : sous le minimum -> surveillance
    sans aucun ordre ; valeur juste au-dessus du minimum mais stop valide impossible -> VENTE INTÉGRALE ; le tout aussi
    après un redémarrage ; jamais de renforcement, comptabilité et historique conservés."""
    eng, db, clock, carnet = await _position(tmp_path, "6")
    await _chute(eng, clock, carnet, 37500.0)                           # 4,50 € : rien n'est possible
    assert _etat(db)["etat"] == "VENTE_IMPOSSIBLE_MINIMUM" and _etat(db).get("verifie_ms")
    assert _ventes(db) == 0
    # redémarrage du serveur : la procédure reprend depuis le journal
    from backend.runner import Engine
    eng2 = Engine(eng.s, db, eng.rest, clock, state_key=getattr(eng, "state_key", None))
    eng2.start()
    clock.advance(61_000)
    await eng2.step()
    assert eng2.held_positions("simulation") and _etat(db)["etat"] == "VENTE_IMPOSSIBLE_MINIMUM"
    # le cours remonte : valeur ≈ 5,51 € >= minimum, mais le stop visé (46 000) est AU-DESSUS du cours -> pas de stop
    # valide ; la vente intégrale est autorisée -> elle est faite, une seule fois
    await _chute(eng2, clock, carnet, 46000.0 * 0.999)
    assert not eng2.held_positions("simulation") and _ventes(db) == 1 and _achats(db) == 1
    assert "BTC-EUR" not in (db.kv_get("protections_simulation") or {})
    d = db.q("SELECT action, accepted, reasons FROM decisions WHERE action='vendre'")
    assert d and any("récupération" in r["reasons"] or "stop atteint" in r["reasons"] for r in d)
    led = eng2._ledger("simulation")
    assert led.s.positions.get("BTC") is None or led.s.positions["BTC"].qty == 0     # comptabilité soldée
    assert db.one("SELECT COUNT(*) n FROM notifications WHERE kind='arret_protection'")["n"] >= 1


async def test_recuperation_protection_valide_prioritaire_sur_la_vente(tmp_path):
    eng, db, clock, carnet = await _position(tmp_path, "6")
    await _chute(eng, clock, carnet, 37500.0)
    assert _etat(db)["etat"] == "VENTE_IMPOSSIBLE_MINIMUM"
    eng._kv_set("position_meta_simulation", {"BTC-EUR": {"strategy": "x", "stop": "44000", "entry_ts": T}}, "simulation")
    await _chute(eng, clock, carnet, 47000.0)                           # ≈ 5,63 € : stop VALIDE possible sous le cours
    e = _etat(db)
    assert e["protege"] and _ventes(db) == 0                            # protégée plutôt que vendue

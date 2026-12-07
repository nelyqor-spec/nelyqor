"""PATCH 6 — protection des investissements et canal de commandes.

Incident reproduit (simulation, 29/11/2026 20:08:57) : TIA-EUR, Momentum, 4,99 € achetés, 16,01802091 TIA, stop visé
0,303556 € -> 16,018 × 0,3036 = 4,86 € < minimum Bitvavo de 5 € : position NON protégeable. Base de TEST isolée
(jamais la production) ; simulateur aux minimums de Bitvavo (aucun contournement)."""
from __future__ import annotations

import json
from decimal import Decimal as D
from typing import Any

import pytest

from backend.core.clock import FakeClock
from backend.core.config import HardLimits
from backend.execution.protection import ProtectionManager
from backend.market_data.models import MarketInfo
from backend.portfolio import profils as P
from backend.portfolio.decision import DecisionEngine
from backend.portfolio.sizing import min_achat_protegeable, size_buy
from backend.storage.channels import MAX_NEW_PER_CYCLE
from tests.conftest import BTC_RAW, post_command
from tests.test_maj_strategies import EveryK, H, trend_df
from tests.test_resilience import make_engine

TIA_RAW = {**BTC_RAW, "market": "TIA-EUR", "base": "TIA", "pricePrecision": 5, "minOrderInBaseAsset": "0.1",
           "minOrderInQuoteAsset": "5"}
TIA = MarketInfo.from_bitvavo(TIA_RAW)
PRIX, STOP, QTY = D("0.31152"), D("0.303556"), D("16.01802091")


def _kw(**over: Any) -> dict[str, Any]:
    kw: dict[str, Any] = dict(equity=D(100), available_quote=D(100), current_exposure=D(0), position_value=D(0),
                              risk=30, confidence=50, limits=HardLimits.load(), market=TIA, fee_rate=D("0.0025"),
                              depth_quote=D(1_000_000), stress_loss_frac=D("0.08"), max_stress_loss_eur=D(8),
                              optimizer_target=D("4.99"), round_up_to_min=True)
    kw.update(over)
    return kw


def test_incident_tia_ancien_dimensionnement_donnait_une_position_non_protegeable():
    assert QTY * STOP < TIA.min_order_quote  # 4,86 € < 5 € : l'incident constaté
    ancien = size_buy(**_kw())
    assert ancien.amount_quote == D(5)  # arrondi au seul minimum d'ACHAT : insuffisant pour le stop


def test_montant_minimal_protegeable_par_crypto():
    mn = min_achat_protegeable(TIA, PRIX, STOP, glissement=D("0.005"))
    assert mn is not None and mn > D(5)
    q = TIA.round_amount(mn / (PRIX * D("1.005")))  # pire cas : glissement à l'achat, quantité arrondie vers le bas
    assert q * STOP >= TIA.min_order_quote and q >= TIA.min_order_base
    # dépend de la distance au stop : stop plus éloigné => montant minimal plus élevé
    loin = min_achat_protegeable(TIA, PRIX, PRIX * D("0.85"))
    assert loin is not None and loin > mn
    assert min_achat_protegeable(TIA, PRIX, D(0)) is None


def test_achat_porte_au_minimum_protegeable_sous_les_plafonds_durs():
    mn = min_achat_protegeable(TIA, PRIX, STOP)
    r = size_buy(**_kw(min_protegeable=mn))
    assert r.amount_quote >= mn and r.binding == "minimum_protegeable"
    assert (r.amount_quote / (PRIX * D("1.005"))) * STOP >= TIA.min_order_quote
    # montant calculé déjà au-dessus : inchangé (le robot n'est pas rendu plus prudent)
    assert size_buy(**_kw(min_protegeable=mn, optimizer_target=D(10))).amount_quote == D(10)


def test_aucune_taille_compatible_achat_refuse_avec_explication():
    mn = min_achat_protegeable(TIA, PRIX, STOP)
    # perte de stress plafonnée à 0,40 € avec 8 % de stress : 5 € maximum < minimum protégeable
    r = size_buy(**_kw(min_protegeable=mn, max_stress_loss_eur=D("0.40")))
    assert r.amount_quote == 0 and r.binding == "minimum_protegeable"
    txt = " ".join(r.reasons)
    assert "minimum protégeable" in txt and "stop de protection valide" in txt and "plafond dur" in txt
    # profil sans arrondi (Prudent) : refus explicite aussi, jamais d'arrondi vers le haut
    r2 = size_buy(**_kw(min_protegeable=mn, round_up_to_min=False))
    assert r2.amount_quote == 0 and "minimum protégeable" in " ".join(r2.reasons)


@pytest.fixture
def tia_pm(engine, sim):
    engine.markets["TIA-EUR"] = TIA
    sim.markets["TIA-EUR"] = TIA
    sim.available["TIA"] = QTY
    sim.last_trade["TIA-EUR"] = PRIX
    return ProtectionManager(engine)


async def test_position_tia_existante_stop_impossible_explication_precise(tia_pm):
    st = await tia_pm.ensure("TIA-EUR", QTY, STOP, bid=PRIX)
    assert not st.protected and st.state == "NONE"
    # PATCH 13 : refus dès la valeur ACTUELLE (4,99 € < 5 €) — un stop serait refusé à son déclenchement
    assert "sous les minimums" in st.reason and ("4.86 €" in st.reason or "valeur actuelle 4.99 €" in st.reason)


async def test_position_tia_stop_releve_au_minimum_valide_quand_le_prix_le_permet(tia_pm, sim):
    sim.last_trade["TIA-EUR"] = D("0.33")
    st = await tia_pm.ensure("TIA-EUR", QTY, STOP, bid=D("0.33"))
    assert st.protected and st.state == "CONFIRMED"
    assert st.trigger is not None and st.trigger > STOP          # relevé, jamais abaissé
    assert st.trigger * QTY >= TIA.min_order_quote              # stop VALIDE chez Bitvavo
    assert st.trigger < D("0.33")                               # sous le prix : pas de déclenchement immédiat


def _tia_engine(tmp_path, profil="agressif", carnet: dict[str, str] | None = None):
    carnet = carnet if carnet is not None else {"ask": "100000"}
    clock = FakeClock(1_770_000_000_000)
    eng, db = make_engine(tmp_path, clock)
    n = 1200
    df = trend_df(n, drift=0.006, seed=11, start=(clock.now_ms() // H - n) * H)
    df = df * (float(PRIX) / float(df["close"].iloc[-1]))
    df["volume"] = 1_000_000.0
    eng.rest.df = df
    eng.rest.markets_raw = [TIA_RAW]
    rest = eng.rest

    async def book() -> list[dict[str, Any]]:  # prix à 6 décimales (le faux Bitvavo arrondit à 2)
        p = rest._px()
        return [{"market": "TIA-EUR", "bid": f"{p * 0.9999:.6f}", "bidSize": "100000", "ask": f"{p * 1.0001:.6f}",
                 "askSize": carnet["ask"], "timestamp": clock.now_ms()}]

    async def t24() -> list[dict[str, Any]]:
        return [{"market": "TIA-EUR", "last": f"{rest._px():.6f}", "volumeQuote": "5000000"}]
    rest.ticker_book, rest.ticker_24h = book, t24
    eng.decider = DecisionEngine([EveryK(30)], eng.limits, eng.fee_taker, eng.fee_maker)
    eng.strategies = eng.decider.strategies
    post_command(eng, "prof", clock.now_ms(), "set_profile", {"profil": profil})
    return eng, db, clock, df


async def test_bout_en_bout_tia_100_euros_achat_stop_baisse_vente_frais(tmp_path):
    eng, db, clock, df = _tia_engine(tmp_path)
    await eng.step()
    assert eng.profile() is None          # PATCH 25 : gestion automatique du risque (commande de profil refusée)
    intent = db.one("SELECT * FROM intents WHERE side='buy'")
    assert intent is not None, [dict(r) for r in db.q("SELECT reasons FROM decisions LIMIT 3")]
    if intent["status"] == "new":  # achat limité au repos : le marché vient à lui
        eng.rest.df = df * 0.997
        clock.advance(5_000)
        await eng.step()
    fills = db.q("SELECT * FROM fills WHERE mode='simulation' ORDER BY ts")
    assert len(fills) == 1 and fills[0]["side"] == "buy"
    # protection posée et relue DANS LE MÊME CYCLE que l'exécution (sans attendre 60 s)
    prot = db.kv_get("protections_simulation")["TIA-EUR"]
    assert prot["protege"] and prot["etat"] == "CONFIRMED", prot
    qty = eng.held_positions("simulation")["TIA-EUR"].qty
    assert qty * D(prot["declencheur"]) >= TIA.min_order_quote  # stop VALIDE (l'incident ne peut plus se produire)
    buy = fills[0]
    cost = D(buy["amount"]) * D(buy["price"])
    led = eng._ledger("simulation")
    assert led.s.cash["EUR"] == D(100) - cost - D(buy["fee_eur"])
    assert cost <= D(100) * HardLimits.load().max_position_fraction  # limites de risque respectées
    # baisse sous le stop : le stop du simulateur vend ; frais comptabilisés
    eng.rest.df = df * (float(prot["declencheur"]) * 0.97 / float(df["close"].iloc[-1]))
    clock.advance(61_000)
    await eng.step()
    fills = db.q("SELECT * FROM fills WHERE mode='simulation' ORDER BY ts")
    assert [f["side"] for f in fills] == ["buy", "sell"]
    sell = fills[1]
    led = eng._ledger("simulation")
    expected = D(100) - cost - D(buy["fee_eur"]) + D(sell["amount"]) * D(sell["price"]) - D(sell["fee_eur"])
    assert abs(led.s.cash["EUR"] - expected) < D("0.000001") and D(sell["fee_eur"]) > 0
    assert not eng.held_positions("simulation") and led.s.realized_eur < 0


@pytest.mark.parametrize("taille", ["30", "10"])
async def test_execution_partielle_protegee_immediatement(tmp_path, taille):
    carnet = {"ask": "100000"}
    eng, db, clock, df = _tia_engine(tmp_path, carnet=carnet)
    await eng.step()
    intent = db.one("SELECT * FROM intents WHERE side='buy'")
    assert intent is not None and intent["order_type"] == "limit", "achat limité attendu pour ce scénario"
    carnet["ask"] = taille  # carnet mince au moment où le marché vient à l'ordre : exécution PARTIELLE
    eng.rest.df = df * 0.997
    clock.advance(5_000)
    await eng.step()
    fills = db.q("SELECT * FROM fills WHERE mode='simulation' AND side='buy'")
    assert len(fills) == 1 and D(fills[0]["amount"]) == D(taille)
    held = eng.held_positions("simulation")["TIA-EUR"]
    prot = db.kv_get("protections_simulation")["TIA-EUR"]
    if held.qty * held.stop >= TIA.min_order_quote:  # 30 TIA ≈ 9,1 € au stop : protégée DANS CE CYCLE
        assert prot["protege"] and prot["etat"] == "CONFIRMED", prot
    else:  # 10 TIA ≈ 3 € : jamais affichée protégée, motif précis, aucun renforcement automatique
        assert not prot["protege"] and "minimum" in prot["raison"], prot
        assert db.one("SELECT COUNT(*) n FROM notifications WHERE kind='arret_protection'")["n"] >= 1


async def test_changement_de_profil_repete_sans_saturation_et_stop_prioritaire(tmp_path):
    clock = FakeClock(1_770_000_000_000)
    eng, db = make_engine(tmp_path, clock)
    await eng.step()
    t = clock.now_ms()
    for i, nom in enumerate(["prudent", "dynamique", "agressif", "dynamique", "prudent", "agressif", "dynamique"]):
        post_command(eng, f"p{i}", t + i, "set_profile", {"profil": nom})
    post_command(eng, "f0", t + 10, "set_filters", {"filtres": []})
    post_command(eng, "stop", t + 20, "emergency_stop", {})
    await eng.process_commands()
    # arrêt d'urgence traité en PREMIER ; seule la DERNIÈRE demande de profil est appliquée
    assert json.loads(db.one("SELECT result FROM control_commands WHERE id='stop'")["result"])["ok"]
    assert eng.guardian.state.name == "PAUSE" and eng.guardian.entries_blocked_mem  # entrées bloquées
    assert eng.profile() is None          # PATCH 25 : profils supprimés, la dernière demande est refusée sans effet
    der = json.loads(db.one("SELECT result FROM control_commands WHERE id='p6'")["result"])
    assert not der["ok"] and "supprimés" in der["reasons"][0]
    rempl = [json.loads(r["result"]) for r in db.q("SELECT result FROM control_commands WHERE id LIKE 'p%' AND "
                                                    "id != 'p6'")]
    assert rempl and all(not r["ok"] and "remplacée" in r["reasons"][0] for r in rempl)
    sat = db.one("SELECT COUNT(*) n FROM notifications WHERE message LIKE '%saturé%'")["n"]
    assert sat == 0  # réglages répétés : aucune fausse alerte de saturation


async def test_saturation_reelle_toujours_signalee(tmp_path):
    clock = FakeClock(1_770_000_000_000)
    eng, db = make_engine(tmp_path, clock)
    await eng.step()
    for i in range(MAX_NEW_PER_CYCLE + 3):
        post_command(eng, f"x{i}", clock.now_ms() + i, "pause", {})
    await eng.process_commands()
    assert db.one("SELECT COUNT(*) n FROM notifications WHERE message LIKE '%saturé%'")["n"] == 1


async def test_commandes_traitees_pendant_un_long_chargement_de_bougies(tmp_path):
    clock = FakeClock(1_770_000_000_000)
    eng, db = make_engine(tmp_path, clock)
    await eng.step()
    rest = eng.rest
    orig = rest.candles

    async def lent(*a: Any, **k: Any) -> Any:
        clock.advance(3_000)  # chaque requête « prend » 3 s
        return await orig(*a, **k)
    rest.candles = lent
    post_command(eng, "stop", clock.now_ms(), "emergency_stop", {})
    await eng.refresh_candles(["BTC-EUR", "ETH-EUR"])
    assert db.one("SELECT status FROM control_commands WHERE id='stop'")["status"] == "done"


def test_profils_inchanges_et_reel_verrouille():
    assert P.ORDER == ("prudent", "equilibre", "dynamique", "agressif") and P.DEFAULT == "equilibre"
    assert P.PROFILS["agressif"].t_min_reduit == 0.0 and P.PROFILS["prudent"].t_min_reduit is None

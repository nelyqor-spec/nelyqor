"""PATCH 14 — analyse haute fréquence, temporalités 1/5/10/30/60 min, stratégie événementielle (observation par défaut,
jamais le réel), Opportunity Radar (API publiques officielles des plateformes), journal des opportunités, API, iPhone.
Données de test SYNTHÉTIQUES aux formats documentés des API (aucune donnée réelle ni transaction)."""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from backend.analyse.haute_frequence import MIN_MS, AnalyseurHF, Bougie, EtatMarche, agreger, analyser
from backend.core.clock import FakeClock
from backend.radar.radar import annonces, bases, cycle, fiabilite
from backend.strategies.evenementiel import StrategieEvenementielle
from tests.test_resilience import make_engine

ROOT = Path(__file__).resolve().parents[1]
T0 = 1_770_000_000_000 // 3_600_000 * 3_600_000  # début d'heure UTC


# ------------------------------------------------------------------ temporalités
def test_agregation_1_5_10_30_60_min_sans_invention_et_bougie_en_cours():
    mins = [Bougie(T0 + i * MIN_MS, 100 + i, 101 + i, 99 + i, 100.5 + i, 1) for i in range(60) if i not in (7, 8)]
    now = T0 + 59 * MIN_MS + 30_000                       # la 60e minute est EN COURS
    for n, attendu in ((5, 12), (10, 6), (30, 2), (60, 1)):
        b = agreger(mins, n, now)
        assert len(b) == attendu, n
        assert all(x["t"] % (n * MIN_MS) == 0 for x in b)  # alignées sur l'heure UTC
    b5 = agreger(mins, 5, now)
    assert b5[1]["minutes"] == 3                           # minutes 7 et 8 absentes : jamais comblées
    assert b5[1]["o"] == 105 and b5[1]["c"] == 109.5 and b5[1]["h"] == 110 and b5[1]["b"] == 104
    assert all(x["close"] for x in b5[:-1]) and not b5[-1]["close"]   # dernière période : en formation
    assert agreger(mins, 60, now)[0]["close"] is False


def test_transactions_construisent_la_minute_et_l_historique_ne_l_ecrase_pas():
    e = EtatMarche("X-EUR")
    e.charger_historique([[T0, "1", "1", "1", "1", "1"], [T0 + MIN_MS, "2", "2", "2", "2", "1"]])
    e.transaction(T0 + MIN_MS + 5_000, 2.5, 3, "buy")
    e.transaction(T0 + MIN_MS + 9_000, 1.5, 1, "sell")
    m = e.minutes[-1]
    assert (m.o, m.h, m.b, m.c, m.va, m.vv) == (2, 2.5, 1.5, 1.5, 3, 1)
    e.transaction(T0 - 5 * MIN_MS, 9, 1, "buy")            # transaction ancienne réordonnée : jamais réécrite
    assert e.minutes[0].c == 1 and len(e.minutes) == 2


def _etat_actif(prix0: float = 100.0, hausse: float = 0.0, pression: float = 0.8) -> tuple[EtatMarche, int]:
    """Marché synthétique : 5 min de cotations, puis (option) une hausse sur la dernière minute avec afflux d'achats."""
    e = EtatMarche("X-EUR")
    t = T0
    for s in range(300):
        p = prix0 * (1 + hausse * (max(0, s - 240) / 60) ** 2)   # hausse ACCÉLÉRÉE sur la dernière minute
        e.carnet([(p * 0.9995, 50.0)] + [(p * 0.999, 50.0)] * 4, [(p * 1.0005, 20.0)] + [(p * 1.001, 20.0)] * 4, t)
        nb = 1 if s < 240 else 6
        for k in range(nb):
            e.transaction(t, p, 0.5, "buy" if (k / nb) < pression or s < 240 and k % 2 == 0 else "sell")
        analyser(e, t)
        t += 1000
    return e, t - 1000


def test_analyse_a_la_seconde_metriques_et_donnees_perimees():
    e, t = _etat_actif(hausse=0.03)
    a = analyser(e, t)
    assert a is not None
    assert a["var_60s"] > 0.02 and a["acceleration"] > 0 and a["pression_acheteuse_30s"] > 0.6
    assert a["afflux_transactions"] > 2 and a["desequilibre_carnet"] > 0.1 and a["spread_bps"] == pytest.approx(10, rel=0.01)
    assert set(a["tendances"]) == {"1m", "5m", "10m", "30m", "1h"} and a["liquidite_eur_1pct"] > 0
    assert analyser(e, t + 11_000) is None                 # carnet de plus de 10 s : aucune analyse sur données périmées
    hf = AnalyseurHF()
    hf.marches["X-EUR"] = e
    assert "X-EUR" in hf.seconde(t) and hf.mesures()["duree_ms_mediane"] is not None


# ------------------------------------------------------------------ stratégie événementielle
def _strat(mode: str = "observation") -> tuple[StrategieEvenementielle, list[dict[str, Any]]]:
    j: list[dict[str, Any]] = []
    s = StrategieEvenementielle(j.append, None, mode)
    s.capital = 1000.0
    s.surveiller("X-EUR", "nouvelle cotation sur Bitvavo", "API Bitvavo", T0 + 10 * 86_400_000)
    return s, j


def _photo(**kw: Any) -> dict[str, Any]:
    base = {"prix": 100.0, "bid": 99.95, "ask": 100.05, "spread_bps": 10.0, "var_10s": 0.01, "var_60s": 0.03,
            "var_5min": 0.05, "acceleration": 0.004, "volatilite_1s": 0.0005, "pression_acheteuse_30s": 0.8,
            "afflux_transactions": 4.0, "desequilibre_carnet": 0.4, "liquidite_eur_1pct": 50_000.0,
            "tendances": {"5m": "haussière"}}
    return {**base, **kw}


def test_entree_motivee_sortie_partielle_suiveur_et_journal():
    s, j = _strat()
    s.seconde({"X-EUR": _photo()}, T0)
    assert "X-EUR" in s.positions and j[-1]["statut"] == "ouverte" and s.ordres == []   # observation : aucun ordre
    pos = s.positions["X-EUR"]
    assert pos.cout <= 50 * 1.0025 + 1e-9                  # 5 % du capital au plus, frais inclus
    s.seconde({"X-EUR": _photo(bid=104.5, ask=104.6, prix=104.55)}, T0 + 60_000)   # +4 % : moitié vendue
    assert pos.partiel and any(x["statut"] == "vente_partielle" for x in j)
    s.seconde({"X-EUR": _photo(bid=101.0, ask=101.1, prix=101.05, pression_acheteuse_30s=0.7)}, T0 + 120_000)
    assert "X-EUR" not in s.positions                      # stop remonté au prix d'entrée + frais : sortie
    c = s.clos[-1]
    assert c["resultat_eur"] > 0 and j[-1]["statut"] == "close" and j[-1]["resultat_eur"] == c["resultat_eur"]
    s.seconde({"X-EUR": _photo()}, T0 + 121_000)
    assert "X-EUR" not in s.positions                      # pas de rachat juste après une sortie (anti-va-et-vient)


def test_refus_motives_sans_bruit_et_essoufflement():
    s, j = _strat()
    s.seconde({"X-EUR": _photo(var_60s=0.001)}, T0)        # aucun mouvement : rien n'est journalisé
    assert not s.positions and not j
    s.seconde({"X-EUR": _photo(spread_bps=200)}, T0)       # mouvement mais spread trop large : refus tracé
    assert not s.positions and j[-1]["statut"] == "non_exploitee" and any("spread" in r for r in j[-1]["raisons"])
    s.seconde({"X-EUR": _photo(spread_bps=200)}, T0 + 1000)
    assert len(j) == 1                                     # pas de trace répétée (10 min)
    s.seconde({"X-EUR": _photo(var_5min=0.6)}, T0 + 700_000)
    assert any("épuisée" in r for r in j[-1]["raisons"])  # ne court pas après un sommet
    s.seconde({"X-EUR": _photo()}, T0 + 800_000)
    assert "X-EUR" in s.positions
    s.seconde({"X-EUR": _photo(pression_acheteuse_30s=0.3, var_10s=-0.002)}, T0 + 810_000)
    assert not s.positions and "essoufflement" in s.clos[-1]["raison"]


def test_chute_brutale_illiquidite_et_donnees_absentes():
    s, _ = _strat()
    s.seconde({"X-EUR": _photo()}, T0)
    s.seconde({"X-EUR": _photo(bid=90.0, ask=90.5, prix=90.2, liquidite_eur_1pct=200.0)}, T0 + 5_000)
    c = s.clos[-1]
    assert c["sortie"] < 90.0 and c["resultat_eur"] < 0    # glissement élevé quand la liquidité s'effondre
    s.seconde({"X-EUR": _photo()}, T0 + 1_000_000)            # après la pause de 15 min suivant une sortie
    s.seconde({}, T0 + 1_000_000 + 5_000)
    s.seconde({}, T0 + 1_000_000 + 45_000)
    assert "absentes" in s.clos[-1]["raison"]              # sortie prudente sans données


def test_mode_simulation_transmet_des_ordres_et_budget_isole():
    s, _ = _strat("simulation")
    s.seconde({"X-EUR": _photo()}, T0)
    assert s.ordres[-1]["cote"] == "buy" and s.ordres[-1]["montant_eur"] <= 50
    s.surveiller("Y-EUR", "annonce", "radar", T0 + 86_400_000)
    s.capital = 100.0                                      # budget 10 € engagé déjà en partie : refus du second achat
    s.seconde({"X-EUR": _photo(), "Y-EUR": _photo()}, T0 + 1000)
    assert "Y-EUR" not in s.positions


# ------------------------------------------------------------------ radar
FIX = {
    "bitvavo": [{"market": "BTC-EUR", "base": "BTC", "status": "trading"}, {"market": "NEW-EUR", "base": "NEW", "status": "auction"}],
    "binance": {"symbols": [{"baseAsset": "BTC", "status": "TRADING"}, {"baseAsset": "ABC", "status": "PRE_TRADING"}]},
    "coinbase": [{"base_currency": "BTC", "status": "online", "trading_disabled": False}],
    "kraken": {"result": {"XXBTZEUR": {"wsname": "XBT/EUR", "status": "online"}}},
    "cryptocom": {"result": {"data": [{"inst_type": "CCY_PAIR", "base_ccy": "BTC", "tradable": True}]}},
}


def test_formats_des_plateformes_et_fiabilite():
    assert bases("bitvavo", FIX["bitvavo"]) == {"BTC": "ouvert", "NEW": "imminent"}
    assert bases("binance", FIX["binance"]) == {"BTC": "ouvert", "ABC": "imminent"}
    assert bases("kraken", FIX["kraken"]) == {"BTC": "ouvert"} and bases("cryptocom", FIX["cryptocom"]) == {"BTC": "ouvert"}
    assert bases("binance", {"inattendu": 1}) == {}
    assert fiabilite("https://www.binance.com/en/support/announcement/x", "binance") == "officielle"
    assert fiabilite("https://binance.com.evil.example/x", "binance") == "presse"
    assert fiabilite("", "binance") == "rumeur"


def test_cycle_reference_puis_nouvelle_cotation_officielle_et_source_en_panne(tmp_path):
    etat, sortie = tmp_path / "etat.json", tmp_path / "radar.json"
    pages = json.loads(json.dumps(FIX))

    def fetch(url: str) -> Any:
        for k, u in (("bitvavo", "bitvavo"), ("binance", "binance"), ("coinbase", "coinbase"), ("kraken", "kraken"),
                     ("cryptocom", "crypto.com")):
            if u in url:
                return pages[k]
        raise ConnectionError("coingecko injoignable (test)")
    r1 = cycle(etat, sortie, fetch, [], T0)
    assert r1["cotations"] == []                            # première lecture : référence, rien n'est « nouveau »
    pages["binance"]["symbols"].append({"baseAsset": "XYZ", "status": "TRADING"})
    pages["coinbase"] = ValueError                           # source en panne : les autres continuent
    r2 = cycle(etat, sortie, lambda u: (_ for _ in ()).throw(ConnectionError()) if "coinbase" in u else fetch(u), [], T0 + 300_000)
    c = [x for x in r2["cotations"] if x["symbole"] == "XYZ"]
    assert c and c[0]["fiabilite"] == "officielle" and c[0]["type"] == "nouvelle" and c[0]["potentiel"] == "indéterminé"
    assert not r2["sources"]["coinbase"]["ok"] and r2["sources"]["binance"]["ok"]
    assert any("non disponibles" in x for x in c[0]["raisons"])   # tokenomics : jamais inventées
    assert json.loads(sortie.read_text())["cotations"][0]["symbole"] == "XYZ"


def test_annonces_presse_ou_officielles_sans_invention():
    arts = [{"titre_original": "Binance Will List Foo (FOO) in the Innovation Zone 2026-12-03 10:00 UTC",
             "url": "https://www.binance.com/en/support/announcement/foo", "source": "Binance", "date_ms": T0},
            {"titre_original": "Rumor: Coinbase to list BAR (BAR)?", "url": "https://blog.example.com/bar", "date_ms": T0},
            {"titre_original": "Bitcoin rises 3%", "url": "https://x.example"}]
    a = annonces(arts, T0)
    assert [(x["symbole"], x["plateforme"], x["fiabilite"]) for x in a] == [("FOO", "binance", "officielle"),
                                                                             ("BAR", "coinbase", "presse")]
    assert a[0]["lancement_ms"] is not None and a[1]["lancement_ms"] is None


# ------------------------------------------------------------------ moteur
async def test_moteur_mode_jamais_reel_nouvelle_cotation_et_radar_strict(tmp_path, monkeypatch):
    clock = FakeClock(T0)
    eng, db = make_engine(tmp_path, clock)
    assert eng.evenementiel.mode == "observation"           # défaut : observation
    assert not eng.set_radar_mode("reel")["ok"] and not eng.set_radar_mode("real")["ok"]
    assert eng.set_radar_mode("simulation")["ok"] and eng.evenementiel.mode == "simulation"
    await eng.step()
    eng.maj_surveillance()                                   # référence posée à la mise en service
    clock.advance(120_000)
    db.exec("UPDATE markets SET first_seen_ms=? WHERE market='ETH-EUR'", (clock.now_ms(),))
    radar = tmp_path / "radar.json"
    radar.write_text(json.dumps({"cotations": [
        {"symbole": "BTC", "plateforme": "binance", "fiabilite": "officielle", "source": "API publique binance"},
        {"symbole": "BTC'; DROP", "plateforme": "binance", "fiabilite": "officielle"},
        {"symbole": "DEAD", "plateforme": "coinbase", "fiabilite": "rumeur"}]}))
    monkeypatch.setenv("NELYQOR_RADAR_FILE", str(radar))
    eng.maj_surveillance()
    surv = eng.evenementiel.surveillance
    assert "ETH-EUR" in surv and surv["ETH-EUR"]["raison"] == "nouvelle cotation sur Bitvavo"
    assert "BTC-EUR" in surv and "binance" in surv["BTC-EUR"]["raison"] and "DEAD-EUR" not in surv
    eng.sauver_evenementiel()
    eng2, _ = make_engine(tmp_path, clock)                   # redémarrage : surveillance et mode restaurés
    assert "ETH-EUR" in eng2.evenementiel.surveillance and eng2.evenementiel.mode == "simulation"


async def test_moteur_seconde_carnet_ws_transactions_et_publication(tmp_path):
    from decimal import Decimal as D

    from backend.market_data.models import OrderBook
    clock = FakeClock(T0)
    eng, db = make_engine(tmp_path, clock)
    book = OrderBook("BTC-EUR")
    book.bids, book.asks = {D(100): D(5)}, {D("100.1"): D(5)}
    mf = SimpleNamespace(book=book, resync_pending=False, last_received_ms=T0, last_exchange_ms=T0 - 40)
    eng.ws_feed = SimpleNamespace(markets={"BTC-EUR": mf}, stats=SimpleNamespace(latencies_ms=[40, 50, 60]))
    eng.hf_transaction("BTC-EUR", T0, 100.05, 0.2, "buy")
    photos = await eng.hf_seconde()
    assert photos["BTC-EUR"]["bid"] == 100.0 and eng.hf_recus == 1
    eng.publier_haute_frequence()
    hf = db.kv_get("haute_frequence")
    assert hf["mesures"]["delai_echange_reception_ms_median"] == 50 and "BTC-EUR" in hf["marches"]


def test_api_radar_et_mode(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from backend.api.app import create_app
    from backend.api.auth import AuthManager, hash_password
    from backend.core.config import Settings
    from backend.storage.channels import DisplayPublisher, open_command_writer
    from backend.storage.db import Database
    s = Settings(db_path=tmp_path / "e.db", role="api", secrets_dir=tmp_path, cookie_secure=True)
    db = Database(s.db_path)
    db.exec("INSERT INTO opportunites(id,ts,marche,origine,statut,mode,score,conditions,raisons) VALUES"
            "('o1',1,'X-EUR','nouvelle cotation','non_exploitee','observation',40,'{}','[\"spread trop large\"]')")
    DisplayPublisher(db, s.display_file, lambda: 1).publish(force=True)
    open_command_writer(s.commands_file).close()
    (tmp_path / "radar.json").write_text(json.dumps({"genere_ms": 1, "cotations": []}))
    monkeypatch.setenv("NELYQOR_RADAR_FILE", str(tmp_path / "radar.json"))
    pw = "un-mot-de-passe-solide-42"
    c = TestClient(create_app(s, AuthManager(hash_password(pw))), base_url="https://t")
    assert c.get("/api/radar").status_code == 401
    h = {"X-CSRF-Token": c.post("/api/login", json={"password": pw}).json()["csrf"]}
    r = c.get("/api/radar").json()
    assert r["radar"]["genere_ms"] == 1 and r["opportunites"][0]["raisons"] == ["spread trop large"]
    assert c.post("/api/control/radar_mode", json={"mode": "reel"}, headers=h).status_code == 422
    assert c.post("/api/control/radar_mode", json={"mode": "simulation"}, headers=h).json()["status"] == "pending"


def test_iphone_reconnexion_retour_arriere_radar_et_libelles():
    js = (ROOT / "frontend" / "app.js").read_text()
    assert "function demarrer(essai)" in js and 'if (e.message === "auth") return;' in js   # pas de connexion forcée
    assert "Votre session a expiré" in js and "btn-maj-retour" in js and "async radar()" in js
    css = (ROOT / "frontend" / "app.css").read_text()
    assert ".gen .grow { min-width: 0; }" in css
    agent = (ROOT / "scripts" / "maj_agent.py").read_text()
    assert '["--revenir", commit] if retour' in agent and "def precedente(" in agent


def test_etude_historique_sans_anticipation():
    import importlib.util
    spec = importlib.util.spec_from_file_location("etude_ev", ROOT / "scripts" / "etude_evenementielle.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    b = [[i * 60_000, 1.0, 1.001, 0.999, 1.0, 10.0] for i in range(60)]
    b[40] = [40 * 60_000, 1.0, 1.03, 1.0, 1.025, 100.0]     # élan + volume (bougie CLÔTURÉE 40)
    b[41] = [41 * 60_000, 1.025, 1.03, 0.97, 0.98, 10.0]     # chute : stop
    ops = m.simuler(b)
    assert len(ops) == 1 and ops[0]["t"] == 41 * 60_000     # entrée à l'ouverture SUIVANTE, jamais sur la bougie du signal
    assert ops[0]["net"] < -0.03                             # stop, glissement et frais comptés
    s = m.stats([0.01, -0.02, 0.03])
    assert s["operations"] == 3 and s["ic95"][0] <= s["moyenne_nette"] <= s["ic95"][1]

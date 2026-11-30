"""PATCH 11 — positions clôturées retirées, comptabilité synchronisée (aucune valorisation périmée présentée comme
actuelle), ventes partielles / complètes, apports distingués des bénéfices. Base de TEST isolée."""
from __future__ import annotations

from decimal import Decimal as D
from pathlib import Path

from fastapi.testclient import TestClient

from backend.api.app import create_app
from backend.api.auth import AuthManager, hash_password
from backend.core.clock import FakeClock
from backend.core.config import Settings
from backend.execution.engine import OrderRequest
from backend.storage.channels import DisplayPublisher
from backend.storage.db import Database
from tests.test_resilience import make_engine

ROOT = Path(__file__).resolve().parents[1]
PW = "un-mot-de-passe-solide-42"
T = 1_770_000_000_000


def _fill(db, i, ts, mk, side, a, px, fee):
    db.exec("INSERT INTO fills(id,intent_id,exchange_order_id,ts,market,side,amount,price,fee,fee_currency,fee_eur,taker,mode)"
            " VALUES(?,?,?,?,?,?,?,?,?,'EUR',?,1,'simulation')", (i, i, i, ts, mk, side, a, px, fee, fee))


def _client(tmp_path, *, prix_tia=True, depot=False):
    """Incident reproduit : achat PUMP + TIA, vente COMPLÈTE de PUMP APRÈS la dernière valorisation du moteur (qui
    contient encore PUMP), puis (option) apport fictif de 500 €."""
    s = Settings(db_path=tmp_path / "engine.db", role="api", secrets_dir=tmp_path, cookie_secure=True)
    db = Database(s.db_path)
    db.kv_set("engine_heartbeat", {"mode": "simulation", "ts": T}, T)
    _fill(db, "b1", T - 9_000_000, "PUMP-EUR", "buy", "2167.148", "0.002365", "0.0128")
    _fill(db, "b2", T - 8_000_000, "TIA-EUR", "buy", "16.01802091", "0.31", "0.0124")
    # valorisation du moteur à T-120 s : PUMP encore détenu (5,19 €) + TIA (4,96 €)
    db.exec("INSERT INTO equity_snapshots VALUES(?,?,?,?,?)", (T - 120_000, "simulation", "100.10", "89.95", "10.15"))
    _fill(db, "s1", T - 60_000, "PUMP-EUR", "sell", "2167.148", "0.0023", "0.0125")     # vente complète APRÈS
    if depot:
        db.exec("INSERT INTO external_flows(id,ts,mode,kind,symbol,amount,value_eur,source,identified) VALUES"
                "('a1',?,'simulation','deposit','EUR','500','500','apport_fictif',1)", (T - 30_000,))
    db.kv_set("position_meta_simulation", {"PUMP-EUR": {"strategy": "trend_following", "stop": "0.00226"},
                                           "TIA-EUR": {"strategy": "momentum", "stop": "0.3035"},
                                           "SOL-EUR": {"strategy": "breakout", "stop": "120"}}, T)
    db.exec("INSERT INTO intents(id,ts,mode,market,side,order_type,amount,status,client_order_id) VALUES"
            "('i-sol',?,'simulation','SOL-EUR','buy','limit','0.1','new','c-sol')", (T,))  # achat SOL en attente
    db.kv_set("protections_simulation", {"TIA-EUR": {"protege": False, "etat": "NONE", "raison": "sous les minimums"}}, T)
    if prix_tia:
        db.kv_set("prix_direct", {"TIA-EUR": {"prix": 0.3, "ms": T - 5_000}}, T)
    DisplayPublisher(db, s.display_file, lambda: T).publish(force=True)
    c = TestClient(create_app(s, AuthManager(hash_password(PW))), base_url="https://t")
    c.post("/api/login", json={"password": PW})
    return c


def test_valorisation_perimee_recalculee_et_coherente(tmp_path):
    pf = _client(tmp_path).get("/api/portfolio").json()
    assert "PUMP-EUR" not in pf["positions_detail"] and "TIA-EUR" in pf["positions_detail"]
    assert pf["valorisation_recalculee"] and not pf.get("valorisation_perimee")
    tia = D("16.01802091")
    cash = D(100) - (D("2167.148") * D("0.002365") + D("0.0128")) - (tia * D("0.31") + D("0.0124")) \
        + D("2167.148") * D("0.0023") - D("0.0125")
    assert D(pf["equity_eur"]) == (cash + tia * D("0.3")).quantize(D("0.01"))
    # cohérence : total = réalisé + latent (au centime), aucun écart ; plus de latent fantôme de PUMP
    tot, r, lat = D(pf["pnl_trading_eur"]), D(pf["pnl_realise_eur"]), D(pf["pnl_latent_eur"])
    assert abs(tot - (r + lat)) <= D("0.01") and pf["pnl_ecart_eur"] is None
    assert lat == (tia * D("0.3") - (tia * D("0.31") + D("0.0124"))).quantize(D("0.01"))


def test_sans_cours_aucun_montant_perime_presente_comme_actuel(tmp_path):
    pf = _client(tmp_path, prix_tia=False).get("/api/portfolio").json()
    assert pf["valorisation_perimee"] is True
    assert pf["equity_eur"] is None and pf["pnl_trading_eur"] is None and pf["pnl_latent_eur"] is None
    assert "en cours de mise à jour" in pf["pnl_note"]


def test_apport_de_500_euros_jamais_compte_comme_benefice(tmp_path):
    a = _client(tmp_path / "a").get("/api/portfolio").json()
    b = _client(tmp_path / "b", depot=True).get("/api/portfolio").json()
    assert D(b["equity_eur"]) - D(a["equity_eur"]) == D(500)          # capital préservé et augmenté
    assert b["pnl_trading_eur"] == a["pnl_trading_eur"]                # résultat inchangé par l'apport
    assert b["apports_nets_eur"] == "500"


def test_positions_closes_retirees_attente_conservee_et_natures(tmp_path):
    c = _client(tmp_path)
    pf = c.get("/api/portfolio").json()
    assert set(pf["positions"]) == {"TIA-EUR", "SOL-EUR"}              # PUMP soldée : retirée ; SOL : achat en attente
    nat = {f["id"]: f["nature"] for f in c.get("/api/orders").json()["fills"]}
    assert nat == {"b1": "ouverture", "b2": "ouverture", "s1": "vente_complete"}
    d = c.get("/api/positions/PUMP-EUR").json()
    assert d["cloturees"] and d["executions"][-1]["nature"] == "vente_complete"   # historique conservé


def test_vente_partielle_distinguee(tmp_path):
    s = Settings(db_path=tmp_path / "engine.db", role="api", secrets_dir=tmp_path, cookie_secure=True)
    db = Database(s.db_path)
    _fill(db, "x1", T - 3000, "BTC-EUR", "buy", "0.002", "50000", "0.25")
    _fill(db, "x2", T - 2000, "BTC-EUR", "sell", "0.001", "51000", "0.13")
    _fill(db, "x3", T - 1000, "BTC-EUR", "sell", "0.001", "52000", "0.13")
    DisplayPublisher(db, s.display_file, lambda: T).publish(force=True)
    c = TestClient(create_app(s, AuthManager(hash_password(PW))), base_url="https://t")
    c.post("/api/login", json={"password": PW})
    nat = {f["id"]: f["nature"] for f in c.get("/api/orders").json()["fills"]}
    assert nat == {"x1": "ouverture", "x2": "vente_partielle", "x3": "vente_complete"}


async def test_moteur_retire_la_fiche_d_une_position_soldee_par_le_stop(tmp_path):
    clock = FakeClock(T)
    eng, db = make_engine(tmp_path, clock)
    await eng.step()
    st = eng.states["BTC-EUR"]
    r = await eng.exec.submit(OrderRequest("BTC-EUR", "buy", "market", amount_quote=D(20),
                                           check=eng._check(st, "buy", D(20), True, D(100), D(100), D(20), "simulation")), D(100))
    assert r.accepted
    eng._kv_set("position_meta_simulation", {"BTC-EUR": {"strategy": "x", "stop": "1", "entry_ts": T}}, "simulation")
    clock.advance(61_000)
    await eng.step()
    assert "BTC-EUR" in db.kv_get("protections_simulation")
    # vente COMPLÈTE hors de la boucle de gestion (comme un stop exécuté entre deux cycles)
    from backend.execution.protection import ProtectionManager
    await ProtectionManager(eng.exec).release_for_exit("BTC-EUR")
    qty = eng.held_positions("simulation")["BTC-EUR"].qty
    r = await eng.exec.submit(OrderRequest("BTC-EUR", "sell", "market", amount=st.info.round_amount(qty), is_entry=False, position_qty=qty,
                                           check=eng._check(st, "sell", D(20), False, D(100), D(100), D(0), "simulation")), D(0))
    assert r.accepted and not eng.held_positions("simulation")
    await eng.manage_positions(eng.exec)
    assert "BTC-EUR" not in (eng._kv_get("position_meta_simulation", {}, "simulation") or {})
    assert "BTC-EUR" not in (db.kv_get("protections_simulation") or {})        # alerte obsolète supprimée
    assert db.q("SELECT COUNT(*) n FROM fills WHERE side='sell'")[0]["n"] == 1  # historique conservé


def test_frontend_prix_adaptes_dans_les_transactions():
    js = (ROOT / "frontend" / "app.js").read_text()
    assert "× ${prixFmt(x.price)}${real" in js and "Vente complète" in js and "Vente partielle" in js
    assert "valo-maj" in js

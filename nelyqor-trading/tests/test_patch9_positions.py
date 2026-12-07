"""PATCH 9 — fiche détaillée des positions : précision des prix, scénarios après frais (aucun objectif inventé),
données réelles (bougies publiées par le moteur, décision d'achat enregistrée, positions clôturées depuis le journal)."""
from __future__ import annotations

import json
import shutil
import subprocess
from decimal import Decimal as D
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend.api.app import create_app
from backend.api.auth import AuthManager, hash_password
from backend.core.clock import FakeClock
from backend.core.config import Settings
from backend.portfolio.decision import Proposal
from backend.storage.channels import DisplayPublisher
from backend.storage.db import Database
from tests.test_resilience import make_engine

ROOT = Path(__file__).resolve().parents[1]
NODE = shutil.which("node")
PW = "un-mot-de-passe-solide-42"


def node(code: str) -> object:
    r = subprocess.run([NODE, "--input-type=module", "-e", code], cwd=ROOT / "frontend", capture_output=True, text=True,
                       timeout=30)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


@pytest.mark.skipif(NODE is None, reason="node absent")
def test_prix_jamais_affiche_nul_et_scenarios_apres_frais():
    out = node("""
import { prixFmt, scenarios, nomStrategie } from "./position.js";
const s1 = scenarios({ qte: 2167.148, cout: 5.13, frais: 0.0025, stop: 0.00226, stopActif: true, tp: null, objectif: 0.00252 });
const s2 = scenarios({ qte: 1, cout: 100, frais: 0.0025, stop: 95, stopActif: false, tp: null, objectif: null });
console.log(JSON.stringify({ pump: prixFmt(0.002365), tia: prixFmt(0.303556), btc: prixFmt(85000), nul: prixFmt(null),
  s1, s2, nom: nomStrategie("trend_following") }));
""")
    assert out["pump"].startswith("0,002365") and out["tia"].startswith("0,303556") and out["btc"].startswith("85")
    assert "0,00 €" not in (out["pump"], out["tia"]) and out["nul"] == "—"
    s1 = out["s1"]
    v = lambda p: 2167.148 * p * (1 - 0.0025) - 5.13  # noqa: E731
    assert abs(s1["fav"]["eur"] - v(0.00252)) < 1e-9 and s1["fav"]["type"] == "statistique"
    assert abs(s1["def"]["eur"] - v(0.00226)) < 1e-9 and s1["def"]["actif"] is True
    assert abs(s1["ratio"] - v(0.00252) / -v(0.00226)) < 1e-9
    assert out["s2"]["fav"] is None and out["s2"]["ratio"] is None and out["s2"]["def"]["actif"] is False  # rien d'inventé
    assert out["nom"] == "Trend following"


def _api(tmp_path):
    s = Settings(db_path=tmp_path / "engine.db", role="api", secrets_dir=tmp_path, cookie_secure=True)
    eng = Database(s.db_path)
    now = 1_770_000_000_000
    eng.kv_set("engine_heartbeat", {"mode": "simulation", "ts": now}, now)
    eng.kv_set("graphique_PUMP-EUR", {"ts": now, "prix": 0.002398, "bougies": {"15m": [[now, 0.0023, 0.0024, 0.0022, 0.00239, 5]]}}, now)
    eng.kv_set("positions_ouvertures", [{"mode": "simulation", "marche": "PUMP-EUR", "ts": now - 60_000, "strategie": "trend_following",
                                         "raisons": ["raison réelle"], "details": {"stop": 0.00226}}], now)
    rows = [("a", now - 9e6, "TIA-EUR", "buy", "16", "0.31", "0.0124"), ("b", now - 8e6, "TIA-EUR", "sell", "16", "0.33", "0.0132"),
            ("c", now - 7e6, "PUMP-EUR", "buy", "2167.148", "0.002365", "0.0128")]
    for i, ts, mk, side, a, px, fee in rows:
        eng.exec("INSERT INTO fills(id,intent_id,exchange_order_id,ts,market,side,amount,price,fee,fee_currency,fee_eur,taker,mode)"
                 " VALUES(?,?,?,?,?,?,?,?,?,'EUR',?,1,'simulation')", (i, i, i, int(ts), mk, side, a, px, fee, fee))
    DisplayPublisher(eng, s.display_file, lambda: now).publish(force=True)
    c = TestClient(create_app(s, AuthManager(hash_password(PW))), base_url="https://t")
    return c


def test_api_fiche_et_positions_cloturees(tmp_path):
    c = _api(tmp_path)
    assert c.get("/api/positions/PUMP-EUR").status_code == 401
    c.post("/api/login", json={"password": PW})
    assert c.get("/api/positions/pump;drop").status_code in (400, 404)
    d = c.get("/api/positions/PUMP-EUR").json()
    assert d["graphique"]["prix"] == 0.002398 and d["ouverture"]["raisons"] == ["raison réelle"]
    assert [x["side"] for x in d["executions"]] == ["buy"] and d["cloturees"] == [] and d["frais_taux"] == "0.0025"
    cl = c.get("/api/positions/cloturees").json()["positions"]
    assert len(cl) == 1 and cl[0]["marche"] == "TIA-EUR"
    attendu = D("16") * D("0.33") - D("16") * D("0.31") - D("0.0124") - D("0.0132")
    assert D(cl[0]["resultat_eur"]) == attendu.quantize(D("0.01"))  # frais inclus, depuis le journal seulement


async def test_moteur_publie_les_bougies_des_positions_et_archive_la_decision(tmp_path):
    from backend.execution.engine import OrderRequest
    clock = FakeClock(1_770_000_000_000)
    eng, db = make_engine(tmp_path, clock)
    await eng.step()
    st = eng.states["BTC-EUR"]
    r = await eng.exec.submit(OrderRequest("BTC-EUR", "buy", "market", amount_quote=D(20),
                                           check=eng._check(st, "buy", D(20), True, D(100), D(100), D(20), "simulation")), D(100))
    assert r.accepted
    appels = []
    orig = eng.rest.candles

    async def compte(m, iv, **k):
        appels.append(iv)
        return await orig(m, iv, **k)
    eng.rest.candles = compte
    await eng.publish_graphs()
    g = db.kv_get("graphique_BTC-EUR")
    assert set(g["bougies"]) == {"1m", "5m", "15m", "1h", "4h", "1d"} and g["prix"]
    assert all(len(v) <= 300 for v in g["bougies"].values())
    # PATCH 10 : toutes les unités lues chez Bitvavo (l'historique du moteur ne contient que des bougies clôturées)
    assert sorted(appels) == ["15m", "1d", "1h", "1m", "4h", "5m"]
    clock.advance(61_000)
    appels.clear()
    await eng.publish_graphs()
    assert appels == ["1m"]                                # 5 et 15 min : toutes les 5 minutes seulement
    p = Proposal("BTC-EUR", "acheter", "trend_following", amount_quote=D(20), reasons=["signal confirmé"], risk=30,
                 confidence=60, edge=0.001, details={"stop": 80000.0, "esperance_nette": 0.004, "inutile": 1})
    eng._archiver_ouverture("simulation", "BTC-EUR", clock.now_ms(), p)
    a = db.kv_get("positions_ouvertures")[-1]
    assert a["raisons"] == ["signal confirmé"] and a["details"] == {"stop": 80000.0, "esperance_nette": 0.004}
    assert a["sortie"]["take_profit_fixe"] is None


def test_frontend_maquette_positions_cliquables_et_onglets():
    js = (ROOT / "frontend" / "app.js").read_text()
    for x in ('data-pos="', '"Graphique"', '"Détails"', '"Analyse"', '"Historique"', "Non protégée",
              # PATCH 19 : intitulés trompeurs remplacés (demande du propriétaire)
              "Objectif statistique indicatif", "Perte estimée au stop", "Rapport objectif / perte", "pas un ordre",
              "NON actif", " l4"):
        assert x in js, x
    css = (ROOT / "frontend" / "app.css").read_text()
    assert ".coin.badge.l4" in css and ".pos-chart-wrap.fs" in css
    assert "position.js" in (ROOT / "frontend" / "sw.js").read_text()

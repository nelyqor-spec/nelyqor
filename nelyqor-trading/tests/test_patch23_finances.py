"""PATCH 23 — cohérence des chiffres financiers affichés (capital, variation, résultat, rendements).

Situation observée : capital engagé 500 € (100 € de départ + 400 € d'apports), capital actuel 470,89 €, variation
−29,11 €, résultat total −29,41 €, « Rendement » +2,17 %. Causes établies :
1. « Rendement » était le rendement pondéré des 2000 DERNIERS instantanés (≈ 33 h), pas depuis le départ ;
2. variation et résultat venaient de deux requêtes évaluées à des instants différents.
"""
from __future__ import annotations

from decimal import Decimal as D
from pathlib import Path

from fastapi.testclient import TestClient

from backend.accounting.ledger import twr
from backend.api.app import _twr_series, create_app
from backend.api.auth import AuthManager, hash_password
from backend.core.config import Settings
from backend.storage.channels import DisplayPublisher
from backend.storage.db import Database

PW = "un-mot-de-passe-solide-42"
M = 60_000
T0 = 1_780_000_000_000 - 1_780_000_000_000 % 3_600_000
N = 3 * 1440                                  # 3 jours, un instantané par minute (comme le moteur)
DEPOT_MIN = 360                               # apport de 400 € après 6 h


def _valeur(i: int) -> float:
    if i < DEPOT_MIN:                         # 100 € -> 90 € avant l'apport
        return 100 - 10 * i / (DEPOT_MIN - 1)
    fin_baisse = N - 2000
    if i < fin_baisse:                        # 490 € -> 460,87 €
        return 490 - (490 - 460.87) * (i - DEPOT_MIN) / (fin_baisse - 1 - DEPOT_MIN)
    return 460.87 + (470.89 - 460.87) * (i - fin_baisse) / 1999       # remontée sur les ~33 dernières heures


def _peupler(path: Path) -> Database:
    db = Database(path)
    for i in range(N):
        v = round(_valeur(i), 2)
        db.exec("INSERT INTO equity_snapshots VALUES(?,?,?,?,?)", (T0 + i * M, "simulation", str(v), str(v), "0"))
    db.exec("INSERT INTO external_flows(id,ts,mode,kind,symbol,amount,value_eur,source,identified) VALUES"
            "('a1',?,'simulation','deposit','EUR','400','400','apport_fictif',1)", (T0 + DEPOT_MIN * M - 30_000,))
    db.kv_set("engine_heartbeat", {"mode": "simulation", "ts": T0 + N * M}, T0 + N * M)
    return db


def _client(tmp_path):
    s = Settings(db_path=tmp_path / "engine.db", role="api", secrets_dir=tmp_path, cookie_secure=True)
    db = _peupler(s.db_path)
    DisplayPublisher(db, s.display_file, lambda: T0 + N * M).publish(force=True)
    c = TestClient(create_app(s, AuthManager(hash_password(PW))), base_url="https://t")
    c.post("/api/login", json={"password": PW})
    return c, db


def test_reproduction_de_l_ancien_rendement_sur_33_heures(tmp_path):
    db = _peupler(tmp_path / "x.db")
    snaps = [dict(r) for r in db.q("SELECT ts, equity_eur FROM equity_snapshots ORDER BY ts DESC LIMIT 2000")][::-1]
    flows = db.q("SELECT ts, kind, value_eur FROM external_flows ORDER BY ts")
    ancien = twr(_twr_series(snaps, flows))
    assert abs(float(ancien) - 0.0217) < 0.0005     # le +2,17 % affiché : 33 dernières heures seulement


def test_chiffres_coherents_depuis_le_depart(tmp_path):
    c, _db = _client(tmp_path)
    pf = c.get("/api/portfolio").json()
    assert pf["capital_initial_eur"] == "100" and pf["apports_nets_eur"] == "400" and pf["capital_engage_eur"] == "500"
    assert D(pf["equity_eur"]) == D("470.89") and D(pf["pnl_trading_eur"]) == D("-29.11")
    assert D(pf["rendement_simple"]) == D("-0.058220")
    attendu = (90 / 100) * (470.89 / 490) - 1                 # sous-périodes avant et après l'apport
    assert abs(float(pf["twr"]) - attendu) < 0.002 and float(pf["twr"]) < 0
    assert pf["twr_depuis_ms"] == T0 and pf["valorisation_source"] == "dernier instantané du moteur"
    assert "rendement_pondere" in pf["definitions"]
    rp = c.get("/api/portefeuilles?periode=max").json()
    pp = next(p for p in rp["portefeuilles"] if p["cle"] == "principal")
    assert pp["resultat_eur"] == pf["pnl_trading_eur"] and pp["rendement"] == pf["rendement_simple"]
    assert pp["valeur_eur"] == pf["equity_eur"]


def test_apport_plus_recent_que_le_dernier_instantane_jamais_compte_comme_gain(tmp_path):
    """Journal cohérent (aucune transaction) : 100 € + 400 € d'apport, valeur stable 500 €. Un apport de 100 € PLUS
    RÉCENT que le dernier instantané est déjà dans la valorisation recalculée (600 €) : ni gain ni rendement."""
    s = Settings(db_path=tmp_path / "engine.db", role="api", secrets_dir=tmp_path, cookie_secure=True)
    db = Database(s.db_path)
    db.exec("INSERT INTO external_flows(id,ts,mode,kind,symbol,amount,value_eur,source,identified) VALUES"
            "('a1',?,'simulation','deposit','EUR','400','400','apport_fictif',1)", (T0 + 30 * M,))
    for i in range(120):
        v = "100" if i < 30 else "500"
        db.exec("INSERT INTO equity_snapshots VALUES(?,?,?,?,?)", (T0 + i * M, "simulation", v, v, "0"))
    db.exec("INSERT INTO external_flows(id,ts,mode,kind,symbol,amount,value_eur,source,identified) VALUES"
            "('a2',?,'simulation','deposit','EUR','100','100','apport_fictif',1)", (T0 + 125 * M,))
    db.kv_set("engine_heartbeat", {"mode": "simulation", "ts": T0 + 126 * M}, T0 + 126 * M)
    DisplayPublisher(db, s.display_file, lambda: T0 + 126 * M).publish(force=True)
    c = TestClient(create_app(s, AuthManager(hash_password(PW))), base_url="https://t")
    c.post("/api/login", json={"password": PW})
    pf = c.get("/api/portfolio").json()
    assert pf["valorisation_source"].startswith("recalculée") and D(pf["equity_eur"]) == D("600")
    assert D(pf["capital_engage_eur"]) == D("600") and D(pf["pnl_trading_eur"]) == 0
    assert D(pf["rendement_simple"]) == 0 and abs(float(pf["twr"])) < 1e-9


def test_interface_un_seul_calcul_et_libelles_explicites():
    js = (Path(__file__).resolve().parents[1] / "frontend" / "app.js").read_text()
    carte = js.split("function portefeuillePrincipal")[1].split("\n}\n")[0]
    assert "pf.pnl_trading_eur" in carte and "pf.rendement_simple" in carte and "rendementRows(pf" in carte
    r = js.split("function rendementRows")[1].split("\n}\n")[0]
    assert "Rendement simple depuis le départ" in r and "Rendement pondéré dans le temps" in r

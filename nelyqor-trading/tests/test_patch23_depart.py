"""PATCH 23 — préparation du nouveau départ : l'ancienne performance est calculée AVANT la suppression et conservée
à part ; l'archive intégrale reste la référence ; ancienne et nouvelle périodes ne sont jamais additionnées."""
from __future__ import annotations

import sqlite3
from decimal import Decimal as D

from fastapi.testclient import TestClient

from backend.api.app import create_app
from backend.api.auth import AuthManager, hash_password
from backend.core import depart
from backend.core.config import Settings
from backend.storage.channels import DisplayPublisher
from backend.storage.db import Database
from tests.test_patch11_synchro import PW, T
from tests.test_patch22_nouveau_depart import CFG, _peupler


def test_capital_avant_depart_par_defaut_egal_au_reglage():
    assert D(depart.CAPITAL_AVANT_DEFAUT) == Settings().initial_capital_eur


def test_anciennes_performances_calculees_avant_suppression_et_conservees(tmp_path):
    db = Database(tmp_path / "engine.db")
    _peupler(db)
    db.kv_set("retour_experience", {"n": 2, "par_categorie": {"perte_normale": 1}, "lecons": ["x"],
                                    "reevaluation": {"par_strategie": []}}, T)
    db.close()
    depart.appliquer(tmp_path / "engine.db", CFG, "abc", T, tmp_path / "arch", None)
    c = sqlite3.connect(tmp_path / "engine.db")
    a = depart._kv(c, depart.CLE_ANCIENNES)
    assert a["capital_initial_eur"] == "100" and a["apports_nets_eur"] == "400" and a["capital_engage_eur"] == "500"
    assert a["capital_final_eur"] == "531.20" and a["resultat_eur"] == "31.20" and a["rendement_simple"] == "0.062400"
    assert a["executions"] == 2 and a["achats"] == 1 and a["ventes"] == 1 and D(a["frais_eur"]) == D("0.2300")
    assert a["retour_experience"]["n"] == 2 and "reevaluation" in a["retour_experience"]
    assert a["depart"]["id"] == "depart-test" and a["historique"] == []
    # la période actuelle repart de zéro : rien de l'ancienne n'y est compté
    assert c.execute("SELECT COUNT(*) FROM fills WHERE mode='simulation'").fetchone()[0] == 0
    assert depart._kv(c, "retour_experience") is None
    c.close()


def test_api_affiche_les_deux_periodes_separement(tmp_path):
    s = Settings(db_path=tmp_path / "engine.db", role="api", secrets_dir=tmp_path, cookie_secure=True)
    db = Database(s.db_path)
    _peupler(db)
    db.close()
    depart.appliquer(s.db_path, CFG, "abc123", T, tmp_path / "archives", s.display_file)
    db = Database(s.db_path)
    db.kv_set("engine_heartbeat", {"mode": "simulation", "ts": T}, T)
    DisplayPublisher(db, s.display_file, lambda: T).publish(force=True)
    c = TestClient(create_app(s, AuthManager(hash_password(PW))), base_url="https://t")
    c.post("/api/login", json={"password": PW})
    pf = c.get("/api/portfolio").json()
    assert pf["capital_initial_eur"] == "500" and pf["capital_engage_eur"] == "500"
    assert pf["performances_avant_depart"]["resultat_eur"] == "31.20"
    assert "archive" not in str(pf["performances_avant_depart"])

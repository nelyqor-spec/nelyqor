"""PATCH 30 — API du bilan quotidien : session exigée, journée jamais enregistrée → 404 (rien n'est reconstitué),
bilan final publié par le moteur → dossier vidéo régénéré, sans secret ; fiche position : objectif sur le prix réel."""
from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend.api.app import create_app
from backend.api.auth import AuthManager, hash_password
from backend.core.config import Settings
from backend.storage.channels import DisplayPublisher
from backend.storage.db import Database

PW = "un-mot-de-passe-solide-42"
NOW = 1_797_000_000_000


DEMO = json.loads((Path(__file__).resolve().parents[1] / "frontend" / "demo_bilan.json").read_text())["jour"]["bilan"]


def _bilan(jour: str) -> dict:
    """Bilan complet produit par le VRAI code du bilan (journal fictif de scripts/generer_demo_bilan.py)."""
    b = copy.deepcopy(DEMO)
    b["jour"] = jour
    # un secret glissé par erreur dans un motif ne doit jamais sortir
    b["operations"][0]["motif_vente"] = "api_key=ABCDEF0123456789ABCDEF0123456789ABCD"
    return b


@pytest.fixture
def client(tmp_path):
    s = Settings(db_path=tmp_path / "engine.db", role="api", secrets_dir=tmp_path, cookie_secure=True)
    eng = Database(s.db_path)
    b = _bilan("2026-12-10")
    eng.exec("INSERT INTO bilans_quotidiens(jour,mode,statut,ts,version,resume,contenu) VALUES(?,?,?,?,?,?,?)",
             ("2026-12-10", "simulation", "final", NOW, 1, json.dumps({"performance_eur": 1.2}), json.dumps(b)))
    eng.kv_set("bilan_quotidien_provisoire_simulation", {**_bilan("2026-12-11"), "statut": "provisoire"}, NOW)
    eng.kv_set("position_meta_simulation", {"BTC-EUR": {"cout_unitaire": 84210.0, "stop_initial": 81000.0}}, NOW)
    DisplayPublisher(eng, s.display_file, lambda: NOW).publish(force=True)
    app = create_app(s, AuthManager(hash_password(PW)))
    c = TestClient(app, base_url="https://testserver")
    return c


def _login(c):
    assert c.post("/api/login", json={"password": PW}).status_code == 200


def test_session_exigee(client):
    assert client.get("/api/bilans").status_code == 401
    assert client.get("/api/bilans/2026-12-10").status_code == 401


def test_liste_finaux_et_provisoire(client):
    _login(client)
    r = client.get("/api/bilans").json()
    assert [f["jour"] for f in r["finaux"]] == ["2026-12-10"]
    assert r["provisoire"]["jour"] == "2026-12-11" and r["provisoire"]["statut"] == "provisoire"
    assert "FICTIF" in r["capital"]


def test_journee_non_enregistree_jamais_reconstituee(client):
    _login(client)
    assert client.get("/api/bilans/2026-11-01").status_code == 404
    assert client.get("/api/bilans/pas-une-date").status_code in (400, 404)


def test_dossier_video_regenere_sans_secret(client):
    _login(client)
    r = client.get("/api/bilans/2026-12-10")
    assert r.status_code == 200
    d = r.json()
    texte = json.dumps(d, ensure_ascii=False)
    assert "ABCDEF0123456789ABCDEF0123456789ABCD" not in texte
    assert "simulation" in d["dossier_video"]["consigne_claude"].lower()
    assert {"rapport.md", "donnees.json", "operations.csv", "consigne_claude.txt"} <= set(d["fichiers"])
    # la journée en cours sort du bilan provisoire
    assert client.get("/api/bilans/2026-12-11").json()["bilan"]["statut"] == "provisoire"

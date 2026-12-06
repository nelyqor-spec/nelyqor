"""PATCH 17 — diagnostic intégré (lecture seule, aucun secret) et version RÉELLEMENT en service."""
from __future__ import annotations

import json
import time
from pathlib import Path

from tests.test_api import _publish_display, client, login  # noqa: F401  (fixture)

ROOT = Path(__file__).resolve().parents[1]


def _hb(now, **k):
    return {"ts": now - 2_000, "mode": "simulation", "data_ok": True, "last_data_ms": now - 3_000, "max_stale_ms": 15_000,
            "boucle_figee": False, "carnets_en_echec": False, "flux_fige": False, "n_markets": 42,
            "last_cycle_ms": now - 4_000, "disque": {"niveau": "ok", "libre_mo": 9000, "ecritures_suspendues": False},
            "flux_ws": {"connecte": True, "vivant": True, "marches": 12, "dernier_message_age_ms": 300, "reconnexions": 2},
            **k}


def test_diagnostic_complet_et_sans_secret(client, tmp_path, monkeypatch):  # noqa: F811
    import backend.api.app as appmod

    monkeypatch.setattr(appmod, "COMMIT", "a" * 40)
    maj = tmp_path / "maj.json"
    maj.write_text(json.dumps({"installee": {"commit": "a" * 40}, "en_cours": False}))
    monkeypatch.setenv("NELYQOR_MAJ_ETAT", str(maj))
    monkeypatch.setenv("NELYQOR_ESSAI_DIR", str(tmp_path / "essai_absent"))
    secret = "SECRET-" + "Z" * 40
    for n in ("bitvavo_api_key", "bitvavo_api_secret", "owner_command_key", "engine_state_key"):
        (tmp_path / n).write_text(secret)
    now = int(time.time() * 1000)
    eng_db, pub = _publish_display(client.settings, now=now, engine_heartbeat=_hb(
        now, derniere_erreur={"type": "KeyError", "ms": now - 1_000}),
        protections_simulation={"BTC-EUR": {"protege": True}, "ETH-EUR": {"protege": False, "raison": "minimum"}})
    eng_db.exec("INSERT INTO notifications(id,ts,severity,kind,dedup_key,message,sent) VALUES(?,?,?,?,?,?,?)",
                ("n1", now - 60_000, "critique", "arret_protection", "k", "Positions simulées NON protégées : ['ETH-EUR']", 1))
    pub.publish(force=True)
    login(client)
    r = client.get("/api/diagnostic")
    assert r.status_code == 200
    d = r.json()
    assert secret not in r.text and "password" not in r.text.lower()
    assert d["version"] == {"version": "2026.12.0", "commit_en_service": "a" * 12, "commit_du_depot": "a" * 12,
                            "coherent": True, "mise_a_jour_en_cours": False, "agent_installe": True}
    assert d["moteur_principal"]["vivant"] is True and d["moteur_principal"]["derniere_erreur"]["type"] == "KeyError"
    assert d["donnees_de_marche"]["donnees_fraiches"] is True
    assert d["bitvavo"]["websocket"]["connecte"] is True and d["bitvavo"]["lecture_des_prix"] == "ok"
    assert d["moteur_essai"]["demarre"] is False
    assert d["protections"] == {"positions_suivies": 2, "non_protegees": ["ETH-EUR"], "alertes_arret_protection_24h": 1}
    assert d["reel"]["autorise_cote_serveur"] is False
    assert d["dernieres_alertes"][0]["type"] == "arret_protection"


def test_diagnostic_signale_une_image_differente_du_depot(client, tmp_path, monkeypatch):  # noqa: F811
    import backend.api.app as appmod

    monkeypatch.setattr(appmod, "COMMIT", "b" * 40)
    maj = tmp_path / "maj.json"
    maj.write_text(json.dumps({"installee": {"commit": "c" * 40}}))
    monkeypatch.setenv("NELYQOR_MAJ_ETAT", str(maj))
    _publish_display(client.settings, now=int(time.time() * 1000), engine_heartbeat=_hb(int(time.time() * 1000)))
    login(client)
    assert client.get("/api/diagnostic").json()["version"]["coherent"] is False


def test_diagnostic_exige_une_session(client):  # noqa: F811
    assert client.get("/api/diagnostic").status_code == 401


def test_commit_de_l_image_construit_par_la_mise_a_jour():
    """La version affichée est celle de l'IMAGE (argument de construction), jamais déduite du dépôt."""
    assert "ARG NELYQOR_COMMIT=inconnu" in (ROOT / "Dockerfile").read_text()
    assert '"$wt/$rel" --build-arg NELYQOR_COMMIT="$(git rev-parse "$1")"' in (ROOT / "scripts/mise_a_jour.sh").read_text()


def test_commit_inconnu_si_invalide(monkeypatch):
    import importlib

    import backend.version as v

    monkeypatch.setenv("NELYQOR_COMMIT", "$(rm -rf /)")
    assert importlib.reload(v).COMMIT == "inconnu"
    monkeypatch.setenv("NELYQOR_COMMIT", "0123456789abcdef0123456789abcdef01234567")
    assert importlib.reload(v).COMMIT.startswith("0123456789ab")
    monkeypatch.delenv("NELYQOR_COMMIT")
    importlib.reload(v)

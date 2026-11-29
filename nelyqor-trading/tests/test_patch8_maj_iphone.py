"""PATCH 8 — mise à jour depuis l'iPhone : processus complet (réussite, échec + restauration automatique, refus),
sécurité (signature, rejeu, version non approuvée, tests GitHub, verrou), moteur, API et isolation.

Vrai dépôt git (origine + « serveur ») et VRAI scripts/mise_a_jour.sh, Docker simulé (fixture de la phase 8) ; GitHub
simulé par un petit serveur HTTP local ; la demande du moteur est lue depuis un fichier."""
from __future__ import annotations

import fcntl
import json
import os
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from backend.core.clock import FakeClock
from backend.core.command_sig import sign
from tests.conftest import post_command
from tests.test_phase8_mise_a_jour import commit, env, git, head  # noqa: F401 — fixture réutilisée
from tests.test_resilience import CMD_KEY, make_engine, signed_payload

ROOT = Path(__file__).resolve().parents[1]
AGENT = ROOT / "scripts" / "maj_agent.py"


class GitHub:
    """Faux API GitHub : runs[sha] = {workflow: conclusion}."""

    def __init__(self) -> None:
        self.runs: dict[str, dict[str, str]] = {}
        gh = self

        class H(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                sha = self.path.split("head_sha=")[1].split("&")[0]
                body = {"workflow_runs": [{"name": n, "conclusion": c, "created_at": "2026-11-30T00:00:00Z"}
                                          for n, c in gh.runs.get(sha, {}).items()]}
                data = json.dumps(body).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *a: object) -> None:
                pass
        self.srv = HTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.srv.server_port}"


@pytest.fixture
def agent(env):  # noqa: F811
    gh = GitHub()
    d = env["tmp"] / "maj"
    key = env["tmp"] / "owner_command_key"
    key.write_text(CMD_KEY.hex())
    dem = env["tmp"] / "demande.json"
    e = {**env["env"], "NELYQOR_UPDATE_DIR": str(env["srv"] / "app"), "NELYQOR_MAJ_DIR": str(d),
         "NELYQOR_MAJ_GITHUB_API": gh.url, "NELYQOR_MAJ_KEY_FILE": str(key),
         "NELYQOR_MAJ_LIRE_DEMANDE": f"cat {dem}", "NELYQOR_MAJ_ALERT_CMD": env["env"]["NELYQOR_UPDATE_ALERT_CMD"],
         "NELYQOR_MAJ_UPDATER": "bash scripts/mise_a_jour.sh"}
    yield {**env, "gh": gh, "dir": d, "dem": dem, "e": e}
    gh.srv.shutdown()


def demander(a, sha: str, nonce: str = "n1", ts: int | None = None, signe: str | None = None, key: bytes = CMD_KEY):
    ts = int(time.time() * 1000) if ts is None else ts
    fields = {"commit": signe or sha}
    a["dem"].write_text(json.dumps({"id": nonce, "commit": sha, "ts": ts, "signature": {
        "signature": sign(key, "update_request", ts, nonce, fields), "sig_ts": ts, "sig_nonce": nonce,
        "sig_fields": fields}}))


def lancer(a, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run([sys.executable, str(AGENT), *args], env=a["e"], capture_output=True, text=True, timeout=120)


def etat(a) -> dict:
    return json.loads((a["dir"] / "etat.json").read_text())


def alertes(a) -> str:
    p = a["tmp"] / "alertes.log"
    return p.read_text() if p.exists() else ""


def test_verification_versions_modifications_approbation(agent):
    v2 = commit(agent["up"], "Nouvelle courbe du capital", {"version": "2"})
    agent["gh"].runs[v2] = {"nelyqor-trading": "success", "nelyqor-deploy-check": "success"}
    r = lancer(agent, "verifier")
    assert r.returncode == 0, r.stderr
    e = etat(agent)
    assert e["installee"]["commit"] == agent["v1"] and e["disponible"]["commit"] == v2
    assert e["disponible"]["approuvee"] and not e["disponible"]["a_jour"] and e["disponible"]["date"]
    assert [m["sujet"] for m in e["disponible"]["modifications"]] == ["Nouvelle courbe du capital"]
    assert head(agent) == agent["v1"]  # vérifier ne modifie rien


def test_installation_complete_reussie_avec_progression_historique_et_notification(agent):
    v2 = commit(agent["up"], "v2", {"version": "2"})
    agent["gh"].runs[v2] = {"nelyqor-trading": "success"}
    demander(agent, v2)
    r = lancer(agent)
    assert r.returncode == 0, r.stdout + r.stderr
    assert head(agent) == v2 and (agent["srv"] / "app" / "version").read_text() == "2"
    e = etat(agent)
    assert e["derniere"]["resultat"] == "reussie" and not e["en_cours"]
    assert e["progression"]["etape"] == "Terminé" and any("1/4" in x for x in e["progression"]["journal"])
    assert e["historique"][0]["statut"] == "ok" and e["historique"][0]["vers"] == v2[:12]
    assert "Mise a jour reussie" in alertes(agent)
    assert (agent["srv"] / "app" / ".env").read_text() == "NELYQOR_REAL_TRADING_ALLOWED=false\n"  # jamais touché
    # même demande relue au cycle suivant : jamais réinstallée (rejeu)
    lancer(agent)
    assert agent["tmp"].joinpath("docker.log").read_text().count("compose up") == 1


def test_echec_de_la_nouvelle_version_restauration_automatique(agent):
    v2 = commit(agent["up"], "v2 cassée", {"version": "2", "CASSE": "1"})
    agent["gh"].runs[v2] = {"nelyqor-trading": "success"}
    demander(agent, v2)
    r = lancer(agent)
    assert r.returncode == 1
    assert head(agent) == agent["v1"] and (agent["srv"] / "app" / "version").read_text() == "1"
    e = etat(agent)
    assert e["derniere"]["resultat"] == "echec_restauree" and "restaurée" in e["derniere"]["raison"]
    assert e["historique"][0]["statut"] == "echec-retour-auto-ok"
    assert "Mise a jour en echec" in alertes(agent)


@pytest.mark.parametrize("cas", ["tests_echoues", "tests_absents", "tests_en_cours", "hors_main", "signature",
                                 "expiree", "commit_different", "sha_invalide"])
def test_refus_sans_rien_installer(agent, cas):
    v2 = commit(agent["up"], "v2", {"version": "2"})
    runs = {"tests_echoues": {"nelyqor-trading": "failure"}, "tests_absents": {},
            "tests_en_cours": {"nelyqor-trading": "in_progress"}}.get(cas, {"nelyqor-trading": "success"})
    agent["gh"].runs[v2] = runs
    sha = v2
    if cas == "hors_main":  # commit présent sur une autre branche de GitHub, jamais fusionné dans main
        git(agent["up"], "checkout", "-q", "-b", "essai")
        sha = commit(agent["up"], "non approuvé", {"version": "x"})
        git(agent["up"], "checkout", "-q", "main")
        git(agent["srv"], "fetch", "-q", "origin", "essai")
        agent["gh"].runs[sha] = {"nelyqor-trading": "success"}
    if cas == "signature":
        demander(agent, sha, key=bytes(32))
    elif cas == "expiree":
        demander(agent, sha, ts=int(time.time() * 1000) - 10 * 60_000)
    elif cas == "commit_different":
        demander(agent, sha, signe=agent["v1"])
    elif cas == "sha_invalide":
        demander(agent, "$(reboot)")
    else:
        demander(agent, sha)
    r = lancer(agent)
    assert r.returncode == 2, r.stdout + r.stderr
    assert head(agent) == agent["v1"]
    assert etat(agent)["derniere"]["resultat"] == "refusee"
    log = agent["tmp"] / "docker.log"
    assert not log.exists() or "compose up" not in log.read_text()


def test_documentation_seule_approuvee_par_le_dernier_commit_teste(agent):
    v2 = commit(agent["up"], "v2", {"version": "2"})
    v3 = commit(agent["up"], "doc", {"docs/NOTE.md": "texte"})
    agent["gh"].runs[v2] = {"nelyqor-trading": "success"}
    demander(agent, v3)
    assert lancer(agent).returncode == 0 and head(agent) == v3


def test_demandes_simultanees_bloquees_par_le_verrou(agent):
    v2 = commit(agent["up"], "v2", {"version": "2"})
    agent["gh"].runs[v2] = {"nelyqor-trading": "success"}
    demander(agent, v2)
    agent["dir"].mkdir(parents=True, exist_ok=True)
    with open(agent["dir"] / ".verrou", "w") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        r = lancer(agent)
    assert "déjà en cours" in r.stdout and head(agent) == agent["v1"]
    assert lancer(agent).returncode == 0 and head(agent) == v2  # traitée une fois le verrou libéré


# ------------------------------------------------------------------ moteur
async def test_moteur_exige_signature_et_une_seule_demande(tmp_path):
    clock = FakeClock(1_770_000_000_000)
    eng, db = make_engine(tmp_path, clock, command_key=CMD_KEY)
    sha = "a" * 40
    post_command(eng, "u0", clock.now_ms(), "update_request", {"password_ok": True, "commit": sha, "sig_fields": {"commit": sha}})
    p1 = signed_payload("update_request", {"commit": sha}, clock.now_ms(), "n1")
    post_command(eng, "u1", clock.now_ms() + 1, "update_request", {**p1, "commit": sha})
    p2 = signed_payload("update_request", {"commit": "b" * 40}, clock.now_ms(), "n2")
    post_command(eng, "u2", clock.now_ms() + 2, "update_request", {**p2, "commit": "b" * 40})
    p3 = signed_payload("update_request", {"commit": "rm -rf /"}, clock.now_ms(), "n3")
    post_command(eng, "u3", clock.now_ms() + 3, "update_request", {**p3, "commit": "rm -rf /"})
    await eng.process_commands()
    res = {r["id"]: json.loads(r["result"]) for r in db.q("SELECT id, result FROM control_commands")}
    assert not res["u0"]["ok"] and "signée" in res["u0"]["reasons"][0]
    assert res["u1"]["ok"]
    assert not res["u2"]["ok"] and "déjà en attente" in res["u2"]["reasons"][0]
    assert not res["u3"]["ok"] and "version invalide" in res["u3"]["reasons"][0]
    d = db.kv_get("maj_demande")
    assert d["commit"] == sha and d["id"] == "n1" and d["signature"]["sig_fields"] == {"commit": sha}
    assert eng.guardian.state.name == "SIMULATION"  # aucune incidence sur l'état du robot ni sur le réel


# ------------------------------------------------------------------ API
def test_api_reauthentification_et_etat(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from backend.api.app import create_app
    from backend.api.auth import AuthManager, hash_password
    from backend.core.config import Settings
    from backend.storage.channels import open_command_writer
    etat_f = tmp_path / "maj" / "etat.json"
    monkeypatch.setenv("NELYQOR_MAJ_ETAT", str(etat_f))
    s = Settings(db_path=tmp_path / "e.db", role="api", secrets_dir=tmp_path, cookie_secure=True)
    open_command_writer(s.commands_file).close()
    pw = "un-mot-de-passe-solide-42"
    c = TestClient(create_app(s, AuthManager(hash_password(pw))), base_url="https://t")
    assert c.get("/api/mises_a_jour").status_code == 401
    csrf = c.post("/api/login", json={"password": pw}).json()["csrf"]
    h = {"X-CSRF-Token": csrf}
    assert c.get("/api/mises_a_jour").json()["service_installe"] is False
    etat_f.parent.mkdir()
    etat_f.write_text(json.dumps({"installee": {"court": "abc"}, "en_cours": False}))
    assert c.get("/api/mises_a_jour").json()["installee"]["court"] == "abc"
    body = {"commit": "c" * 40, "password": pw, "signature": "x", "sig_ts": 1, "sig_nonce": "n", "sig_fields": {}}
    assert c.post("/api/control/mise_a_jour", json=body).status_code == 403                    # CSRF
    assert c.post("/api/control/mise_a_jour", json={**body, "password": "faux"}, headers=h).status_code == 401
    assert c.post("/api/control/mise_a_jour", json={**body, "commit": "main; reboot"}, headers=h).status_code == 422
    r = c.post("/api/control/mise_a_jour", json=body, headers=h)
    assert r.status_code == 200 and r.json()["status"] == "pending"


def test_isolation_aucun_socket_docker_aucun_shell_et_service_borne():
    compose = (ROOT / "compose.yaml").read_text()
    assert "docker.sock" not in compose and "/maj:ro" in compose
    agent = AGENT.read_text()
    assert "shell=True" not in agent and "os.system" not in agent and "SHA.fullmatch(commit)" in agent
    unit = (ROOT / "deploy" / "systemd" / "nelyqor-maj.service").read_text()
    for opt in ("NoNewPrivileges=yes", "PrivateTmp=yes", "ProtectSystem=full", "ProtectHome=read-only"):
        assert opt in unit
    assert os.access(ROOT / "scripts" / "installer_maj_iphone.sh", os.X_OK)
    js = (ROOT / "frontend" / "app.js").read_text()
    assert 'signed("update_request"' in js and "maj-code" in js and "INSTALLER" in js

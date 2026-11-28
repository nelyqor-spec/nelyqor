"""Phase 8 — externalisation automatique des sauvegardes : copie hors du serveur des seuls fichiers chiffrés et
authentifiés, vérification par RELECTURE (sha256 + HMAC), détection d'une copie distante altérée, rappel si non
configurée, aucune fuite de la phrase de passe."""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
pytestmark = pytest.mark.skipif(shutil.which("openssl") is None, reason="openssl requis")


def _sh(script: str, *args: str, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["bash", f"scripts/{script}", *args], cwd=ROOT, env=env, capture_output=True, text=True,
                          timeout=120)


@pytest.fixture
def setup(tmp_path):
    vol = tmp_path / "volumes"
    for v in ("engine_data", "engine_state", "api_data"):
        (vol / f"nelyqor_{v}" / "_data").mkdir(parents=True)
    import sqlite3
    sqlite3.connect(vol / "nelyqor_engine_data/_data/engine.db").execute("CREATE TABLE t(x)")
    sqlite3.connect(vol / "nelyqor_api_data/_data/api.db").execute("CREATE TABLE t(x)")
    (vol / "nelyqor_engine_state/_data/etat_moteur.json").write_text("{}")
    pw = tmp_path / "pass"
    pw.write_text("phrase-de-test-factice-tres-longue")
    remote = tmp_path / "backup_remote"
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    (bin_ / "curl").write_text("#!/bin/sh\nexit 0\n")  # alertes : aucun envoi réel
    (bin_ / "curl").chmod(0o755)
    env = {**os.environ, "NELYQOR_VOLUMES_DIR": str(vol), "NELYQOR_BACKUP_PASS_FILE": str(pw),
           "NELYQOR_BACKUP_REMOTE_FILE": str(remote), "NELYQOR_UPDATE_STATE": str(tmp_path / "etat"),
           "NELYQOR_ALERT_NTFY_FILE": str(tmp_path / "pas_de_ntfy"), "PATH": f"{bin_}:{os.environ['PATH']}"}
    bk = tmp_path / "bk"
    r = _sh("backup.sh", str(bk), env=env)
    assert r.returncode == 0, r.stderr
    return {"tmp": tmp_path, "env": env, "bk": bk, "remote": remote, "pw": pw}


def test_folder_destination_copies_only_encrypted_and_verifies(setup):
    ext = setup["tmp"] / "externe"
    setup["remote"].write_text(f"dossier:{ext}\n")
    (setup["bk"] / "notes-en-clair.txt").write_text("ne doit pas sortir")
    r = _sh("externaliser_sauvegardes.sh", str(setup["bk"]), env=setup["env"])
    assert r.returncode == 0, r.stdout + r.stderr
    assert "EXTERNALISÉE" in r.stdout and "relus et vérifiés" in r.stdout
    names = sorted(p.name for p in ext.iterdir())
    assert names and all(n.endswith((".enc", ".enc.sha256", ".enc.hmac")) for n in names)
    assert any(n.startswith("engine-") for n in names) and any(n.startswith("etat-moteur-") for n in names)
    assert any(n.startswith("api-") for n in names)
    assert not any(setup["pw"].read_bytes() in p.read_bytes() for p in ext.iterdir())
    assert (setup["tmp"] / "etat" / "derniere_externalisation").exists()
    # idempotent : relancer ne recopie ni n'échoue
    assert _sh("externaliser_sauvegardes.sh", str(setup["bk"]), env=setup["env"]).returncode == 0


def test_tampered_remote_copy_is_detected(setup):
    ext = setup["tmp"] / "externe"
    setup["remote"].write_text(f"dossier:{ext}\n")
    assert _sh("externaliser_sauvegardes.sh", str(setup["bk"]), env=setup["env"]).returncode == 0
    eng = next(ext.glob("engine-*.db.enc"))
    eng.write_bytes(eng.read_bytes()[:-1] + b"\x00")  # copie distante abîmée (disque, transfert)
    r = _sh("externaliser_sauvegardes.sh", str(setup["bk"]), env=setup["env"])
    assert r.returncode == 1 and "différente de l'original" in r.stderr


def test_not_configured_and_bad_destinations(setup):
    r = _sh("externaliser_sauvegardes.sh", str(setup["bk"]), env=setup["env"])
    assert r.returncode == 3 and "NON CONFIGURÉE" in r.stdout
    for bad in ("ftp:quelque-part", "dossier:/tmp/x;rm -rf /", "sans-deux-points"):
        setup["remote"].write_text(bad + "\n")
        r = _sh("externaliser_sauvegardes.sh", str(setup["bk"]), env=setup["env"])
        assert r.returncode == 1, bad


def test_scheduled_backup_reminds_weekly_when_not_configured(setup):
    log = setup["tmp"] / "alertes.log"
    (setup["tmp"] / "bin" / "curl").write_text(f"#!/bin/sh\necho \"$*\" >> {log}\nexit 0\n")
    ntfy = setup["tmp"] / "ntfy"
    ntfy.write_text("https://ntfy.invalid/sujet\n")
    env = {**setup["env"], "NELYQOR_ALERT_NTFY_FILE": str(ntfy)}
    for _ in range(2):
        r = _sh("sauvegarde_auto.sh", str(setup["bk"]), env=env)
        assert r.returncode == 0, r.stderr
    assert log.read_text().count("externalisees") == 1  # un seul rappel par semaine


def test_failed_externalization_alerts(setup):
    setup["remote"].write_text("rclone:inexistant:nelyqor\n")
    env = {**setup["env"], "PATH": f"{setup['tmp'] / 'bin'}:/usr/bin:/bin"}
    if shutil.which("rclone", path=env["PATH"]):
        pytest.skip("rclone installé : cas non reproductible ici")
    r = _sh("sauvegarde_auto.sh", str(setup["bk"]), env=env)
    assert r.returncode == 1 and "rclone absent" in r.stdout + r.stderr

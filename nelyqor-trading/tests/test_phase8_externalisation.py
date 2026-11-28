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


def test_corruption_during_transfer_is_detected(setup):
    ext = setup["tmp"] / "externe"
    setup["remote"].write_text(f"dossier:{ext}\n")
    real_cp = shutil.which("cp")
    # cp défaillant (disque distant, réseau) : la copie du moteur arrive abîmée ; la RELECTURE doit le voir
    (setup["tmp"] / "bin" / "cp").write_text(
        f'#!/bin/sh\n{real_cp} "$@" || exit 1\nfor a; do last=$a; done\n'
        'case "$last" in *engine-*.db.enc.part) printf x >> "$last" ;; esac\n')
    (setup["tmp"] / "bin" / "cp").chmod(0o755)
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


def test_partial_remote_copy_is_repaired(setup):
    ext = setup["tmp"] / "externe"
    setup["remote"].write_text(f"dossier:{ext}\n")
    assert _sh("externaliser_sauvegardes.sh", str(setup["bk"]), env=setup["env"]).returncode == 0
    old = next(ext.glob("etat-moteur-*.tar.enc"))
    old.write_bytes(old.read_bytes()[:10])  # copie interrompue (disque plein, coupure)
    assert _sh("externaliser_sauvegardes.sh", str(setup["bk"]), env=setup["env"]).returncode == 0
    assert old.read_bytes() == (setup["bk"] / old.name).read_bytes()
    assert not list(ext.glob(".*.part"))


def test_destination_whitelist(setup):
    for bad in ("ssh:-oProxyCommand=x:/p", "ssh:moi@nas:/p'; rm -rf ~ #", "ssh:moi@nas:/a b", "dossier:/x/-y",
                "rclone:d:(x)+"):
        setup["remote"].write_text(bad + "\n")
        r = _sh("externaliser_sauvegardes.sh", str(setup["bk"]), env=setup["env"])
        assert r.returncode == 1 and "refusée" in r.stderr, bad


def test_hung_externalization_is_bounded_and_alerts(setup):
    log = setup["tmp"] / "alertes.log"
    bin_ = setup["tmp"] / "bin"
    (bin_ / "curl").write_text(f"#!/bin/sh\necho \"$*\" >> {log}\nexit 0\n")
    (bin_ / "rsync").write_text("#!/bin/sh\nsleep 30\n")  # NAS figé
    (bin_ / "rsync").chmod(0o755)
    ntfy = setup["tmp"] / "ntfy"
    ntfy.write_text("https://ntfy.invalid/sujet\n")
    setup["remote"].write_text("ssh:moi@nas.example:/volume1/nelyqor\n")
    env = {**setup["env"], "NELYQOR_ALERT_NTFY_FILE": str(ntfy), "NELYQOR_EXTERNALISATION_TIMEOUT_S": "2"}
    t0 = __import__("time").time()
    r = _sh("sauvegarde_auto.sh", str(setup["bk"]), env=env)
    assert r.returncode == 1 and __import__("time").time() - t0 < 25
    assert "VÉRIFIÉE" in r.stdout and "interrompue" in (r.stdout + r.stderr)
    assert "Externalisation" in log.read_text()


def test_install_bounds_backup_service_duration():
    assert "TimeoutStartSec=2h" in (ROOT / "scripts/install_serveur.sh").read_text()

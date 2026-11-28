"""Phase 8 — mise à jour sans réinstallation ni perte de données, retour automatique et manuel à la version précédente.

Vrai dépôt git (origine + clone de « serveur ») ; Docker SIMULÉ par un script qui journalise les appels et dont la
santé dépend du code réellement extrait : une version contenant le fichier `CASSE` ne démarre pas sainement,
`CASSE_CONSTRUCTION` fait échouer la construction. Les volumes ne sont jamais supprimés (aucun `down -v`)."""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
COMPOSE_OK = ("services:\n  engine:\n    environment:\n"
              "      NELYQOR_REAL_TRADING_ALLOWED: ${NELYQOR_REAL_TRADING_ALLOWED:-false}\n")

FAKE_DOCKER = r"""#!/usr/bin/env bash
# faux docker : journalise ; la santé dépend du code EXTRAIT (répertoire courant) au moment du `compose up` :
#   CASSE : jamais sain ; PERIME : conteneurs « healthy » mais aucun battement du NOUVEAU moteur ;
#   CASSE_APRES : sain au 1er contrôle puis plus jamais (tombe après une minute).
# `build -t TAG DIR` échoue si DIR contient CASSE_CONSTRUCTION.
echo "$*" >> "$FAKE_LOG"
case "$1 $2" in
  "compose up")
    if [ -e CASSE ]; then echo casse; elif [ -e PERIME ]; then echo perime; elif [ -e CASSE_APRES ]; then echo flaky
    else echo healthy; fi > "$FAKE_STATE/sante"
    echo 0 > "$FAKE_STATE/compteur"
    cat "$FAKE_STATE/image_local" > "$FAKE_STATE/en_service"; exit 0 ;;
  "compose ps") echo "cid-$3"; exit 0 ;;
  "compose exec")
    s=$(cat "$FAKE_STATE/sante")
    if [ "$4" = engine ]; then  # battement du NOUVEAU moteur
      [ "$s" = perime ] && exit 1
      if [ "$s" = flaky ]; then n=$(cat "$FAKE_STATE/compteur"); echo $((n + 1)) > "$FAKE_STATE/compteur"; [ "$n" = 0 ]; exit $?; fi
    fi
    [ "$s" = healthy ] || [ "$s" = perime ] || [ "$s" = flaky ]; exit $? ;;
  "compose stop") exit 0 ;;
  "compose down") echo "INTERDIT down" >> "$FAKE_LOG"; exit 0 ;;
  "image ls") exit 0 ;;
esac
case "$1" in
  build) [ -e "$4/CASSE_CONSTRUCTION" ] && exit 1; git -C "$4" rev-parse --short=12 HEAD > "$FAKE_STATE/tag_${3##*:}"; exit 0 ;;
  inspect) case "$3" in *StartedAt*) date -u +%Y-%m-%dT%H:%M:%S.000000000Z ;;
           *) [ "$(cat "$FAKE_STATE/sante")" = casse ] && echo unhealthy || echo healthy ;; esac; exit 0 ;;
  tag) src=$2; dst=$3
       if [ "$src" = nelyqor-trading:local ]; then cat "$FAKE_STATE/image_local" > "$FAKE_STATE/tag_${dst##*:}"
       else [ -f "$FAKE_STATE/tag_${src##*:}" ] || exit 1; cat "$FAKE_STATE/tag_${src##*:}" > "$FAKE_STATE/image_local"; fi; exit 0 ;;
  image) [ -f "$FAKE_STATE/tag_${3##*:}" ]; exit $? ;;
  rmi) exit 0 ;;
esac
exit 0
"""


def git(cwd: Path, *a: str) -> str:
    return subprocess.run(["git", *a], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def commit(repo: Path, msg: str, files: dict[str, str | None]) -> str:
    for name, content in files.items():
        p = repo / "app" / name
        if content is None:
            p.unlink(missing_ok=True)
        else:
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(content)
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", msg)
    return git(repo, "rev-parse", "HEAD")


@pytest.fixture
def env(tmp_path):
    if shutil.which("git") is None:
        pytest.skip("git absent")
    up = tmp_path / "origine"
    up.mkdir()
    git(up, "init", "-q", "-b", "main")
    git(up, "config", "user.email", "t@example.invalid")
    git(up, "config", "user.name", "t")
    v1 = commit(up, "v1", {"compose.yaml": COMPOSE_OK, "version": "1",
                           "scripts/mise_a_jour.sh": (ROOT / "scripts/mise_a_jour.sh").read_text()})
    srv = tmp_path / "serveur"
    git(tmp_path, "clone", "-q", str(up), str(srv))
    state, fake = tmp_path / "etat", tmp_path / "fake"
    state.mkdir()
    fake.mkdir()
    (fake / "image_local").write_text(git(srv, "rev-parse", "--short=12", "HEAD") + "\n")
    (fake / "en_service").write_text(git(srv, "rev-parse", "--short=12", "HEAD") + "\n")
    (fake / "sante").write_text("healthy\n")
    (srv / "app" / ".env").write_text("NELYQOR_REAL_TRADING_ALLOWED=false\n")  # non suivi : ne doit jamais bouger
    d = tmp_path / "bin"
    d.mkdir()
    (d / "docker").write_text(FAKE_DOCKER)
    (d / "docker").chmod(0o755)
    (d / "alerte").write_text(f'#!/usr/bin/env bash\necho "$1|$2" >> {tmp_path}/alertes.log\n')
    (d / "restaurer").write_text(f'#!/usr/bin/env bash\necho "$1" >> {tmp_path}/restaurations.log\n')
    (d / "sauvegarde_en_echec").write_text("#!/usr/bin/env bash\necho disque plein; exit 1\n")
    for n in ("alerte", "restaurer", "sauvegarde_en_echec"):
        (d / n).chmod(0o755)
    save = tmp_path / "sauvegardes" / "engine-20261128T000000Z.db.enc"
    save.parent.mkdir()
    save.write_text("x")
    e = {**os.environ, "PATH": f"{d}:{os.environ['PATH']}", "NELYQOR_UPDATE_TEST": "1", "NELYQOR_UPDATE_STATE": str(state),
         "NELYQOR_UPDATE_WAIT_S": "4", "NELYQOR_UPDATE_POLL_S": "1", "NELYQOR_UPDATE_STABLE": "2", "FAKE_LOG": str(tmp_path / "docker.log"),
         "FAKE_STATE": str(fake), "NELYQOR_UPDATE_BACKUP_CMD": f"echo VÉRIFIÉE {save} (authentification + déchiffrement + intégrité ok)",
         "NELYQOR_UPDATE_ALERT_CMD": str(d / "alerte"), "NELYQOR_UPDATE_RESTORE_CMD": str(d / "restaurer")}
    return {"up": up, "srv": srv, "state": state, "fake": fake, "env": e, "tmp": tmp_path, "v1": v1, "save": save}


def run(c, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["bash", "scripts/mise_a_jour.sh", *args], cwd=c["srv"] / "app", env=c["env"],
                          capture_output=True, text=True, timeout=60)


def head(c) -> str:
    return git(c["srv"], "rev-parse", "HEAD")


def test_update_then_manual_rollback(env):
    v2 = commit(env["up"], "v2", {"version": "2"})
    r = run(env, "--verifier")
    assert r.returncode == 0 and "1 nouvelle(s)" in r.stdout
    r = run(env, "--appliquer")
    assert r.returncode == 0, r.stdout + r.stderr
    assert head(env) == v2 and (env["srv"] / "app" / "version").read_text() == "2"
    assert "MISE À JOUR RÉUSSIE" in r.stdout
    assert (env["fake"] / f"tag_version-{env['v1'][:12]}").exists()  # image précédente conservée
    assert (env["srv"] / "app" / ".env").read_text() == "NELYQOR_REAL_TRADING_ALLOWED=false\n"
    hist = (env["state"] / "versions.log").read_text()
    assert f"{env['v1'][:12]}\t{v2[:12]}\tok\t{env['save']}" in hist
    r = run(env, "--revenir")  # retour manuel à la version précédente : image conservée, sans reconstruction
    assert r.returncode == 0, r.stdout + r.stderr
    assert head(env) == env["v1"] and (env["fake"] / "image_local").read_text().strip() == env["v1"][:12]
    log = (env["tmp"] / "docker.log").read_text()
    assert "INTERDIT" not in log and "down" not in log  # volumes jamais supprimés


def test_broken_version_rolls_back_automatically(env):
    v2 = commit(env["up"], "v2 cassée", {"version": "2", "CASSE": "1"})
    r = run(env, "--appliquer")
    assert r.returncode == 1
    assert "retour automatique" in r.stdout and head(env) == env["v1"]
    assert (env["fake"] / "sante").read_text().strip() == "healthy"
    assert (env["fake"] / "en_service").read_text().strip() == env["v1"][:12]
    assert f"{v2[:12]}\techec-retour-auto-ok" in (env["state"] / "versions.log").read_text()
    assert "Mise a jour ANNULEE" in (env["tmp"] / "alertes.log").read_text()


def test_build_failure_stops_nothing(env):
    commit(env["up"], "v2 ne se construit pas", {"CASSE_CONSTRUCTION": "1"})
    r = run(env, "--appliquer")
    assert r.returncode == 1 and "aucun conteneur n'a été arrêté" in r.stdout
    assert head(env) == env["v1"]
    assert "compose up" not in (env["tmp"] / "docker.log").read_text()
    assert not (env["srv"] / "app" / "CASSE_CONSTRUCTION").exists()  # le code en service n'a jamais été touché


def test_refusals(env):
    # drapeau du réel activé par défaut dans la version cible : refus
    commit(env["up"], "réel par défaut", {"compose.yaml": COMPOSE_OK.replace(":-false", ":-true")})
    r = run(env, "--appliquer")
    assert r.returncode == 1 and "drapeau du réel" in r.stdout and head(env) == env["v1"]
    # modifications locales du code suivi : refus (elles seraient perdues)
    (env["srv"] / "app" / "version").write_text("modifié à la main")
    r = run(env, "--appliquer")
    assert r.returncode == 1 and "modifications locales" in r.stdout
    git(env["srv"], "checkout", "--", "app/version")
    # commit étranger à origin/main : refus
    git(env["srv"], "config", "user.email", "t@example.invalid")
    git(env["srv"], "config", "user.name", "t")
    (env["srv"] / "app" / "x").write_text("x")
    git(env["srv"], "add", "-A")
    git(env["srv"], "commit", "-q", "-m", "local")
    local = head(env)
    git(env["srv"], "checkout", "-q", env["v1"])
    r = run(env, "--appliquer", local)
    assert r.returncode == 1 and "ne fait pas partie" in r.stdout


def test_backup_failure_blocks_update(env):
    commit(env["up"], "v2", {"version": "2"})
    env["env"]["NELYQOR_UPDATE_BACKUP_CMD"] = "sauvegarde_en_echec"
    r = run(env, "--appliquer")
    assert r.returncode == 1 and "sauvegarde en échec" in r.stdout and head(env) == env["v1"]


def test_rollback_with_data_restores_pre_update_backup(env):
    commit(env["up"], "v2", {"version": "2"})
    assert run(env, "--appliquer").returncode == 0
    r = run(env, "--revenir", "--avec-donnees")
    assert r.returncode == 0, r.stdout + r.stderr
    assert (env["tmp"] / "restaurations.log").read_text().strip() == str(env["save"])
    assert head(env) == env["v1"] and "compose stop engine api" in (env["tmp"] / "docker.log").read_text()


@pytest.mark.parametrize("marker", ["PERIME", "CASSE_APRES"])
def test_health_check_rejects_stale_heartbeat_and_late_failure(env, marker):
    # contre-expertise P1-1 : battement de l'ANCIEN moteur, ou version qui tombe après le 1er contrôle
    commit(env["up"], f"v2 {marker}", {"version": "2", marker: "1"})
    r = run(env, "--appliquer")
    assert r.returncode == 1 and "retour automatique" in r.stdout, r.stdout
    assert head(env) == env["v1"]
    assert "echec-retour-auto-ok" in (env["state"] / "versions.log").read_text()


def test_hardcoded_real_flag_refused(env):
    bad = COMPOSE_OK + "  api:\n    environment:\n      NELYQOR_REAL_TRADING_ALLOWED: \"true\"\n"
    commit(env["up"], "réel codé en dur", {"compose.yaml": bad})
    r = run(env, "--appliquer")
    assert r.returncode == 1 and "drapeau du réel" in r.stdout


def test_externalization_failure_does_not_block_update(env):
    commit(env["up"], "v2", {"version": "2"})
    d = env["tmp"] / "bin" / "sauvegarde_externalisation_ko"
    d.write_text(f"#!/usr/bin/env bash\necho 'VÉRIFIÉE {env['save']} (authentification + déchiffrement + intégrité ok)'\n"
                 "echo 'ÉCHEC de l'externalisation : rsync vers nas'; exit 1\n")
    d.chmod(0o755)
    env["env"]["NELYQOR_UPDATE_BACKUP_CMD"] = str(d)
    r = run(env, "--appliquer")
    assert r.returncode == 0 and "ATTENTION" in r.stdout, r.stdout


def test_rollback_to_named_version_restores_its_own_backup(env):
    v2 = commit(env["up"], "v2", {"version": "2"})
    assert run(env, "--appliquer").returncode == 0
    save2 = env["tmp"] / "sauvegardes" / "engine-20261129T000000Z.db.enc"
    save2.write_text("y")
    env["env"]["NELYQOR_UPDATE_BACKUP_CMD"] = f"echo VÉRIFIÉE {save2} (ok)"
    commit(env["up"], "v3", {"version": "3"})
    assert run(env, "--appliquer").returncode == 0
    r = run(env, "--revenir", env["v1"], "--avec-donnees")  # retour à v1 : sauvegarde faite en QUITTANT v1
    assert r.returncode == 0, r.stdout + r.stderr
    assert (env["tmp"] / "restaurations.log").read_text().strip() == str(env["save"])
    assert head(env) == env["v1"] and v2 != env["v1"]

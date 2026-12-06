"""PATCH 17 — réinitialisation de la « Nelyqor Trading — Phrase secrète de confirmation » depuis le serveur
(scripts/reinitialiser_phrase.sh). Docker est remplacé par un double qui exécute la VRAIE saisie (set_password.py)
hors conteneur ; tout le reste du script (copie de sécurité, droits, journal, annulation) est exécuté tel quel."""
from __future__ import annotations

import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from backend.api.auth import hash_password
from backend.core.command_sig import derive_key, new_salt

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "reinitialiser_phrase.sh"
ANCIENNE = "ancienne phrase oubliee 2026"
NOUVELLE = "Une toute nouvelle phrase très longue"
MDP = "mot-de-passe-solide-42"

pytestmark = pytest.mark.skipif(os.geteuid() != 0 or not shutil.which("bash"), reason="exige root (chown) et bash")


def _monter(tmp: Path) -> tuple[Path, Path, dict[str, str]]:
    sec, state, bin_ = tmp / "secrets", tmp / "state", tmp / "bin"
    for d in (sec, state, bin_):
        d.mkdir()
    (sec / "owner_password_hash").write_text(hash_password(MDP) + "\n")
    sel = new_salt()
    (sec / "owner_command_salt").write_text(sel + "\n")
    (sec / "owner_command_key").write_text(derive_key(ANCIENNE, sel).hex() + "\n")
    (bin_ / "docker").write_text(f"""#!/usr/bin/env bash
echo "docker $*" >> "{tmp}/docker.log"
case "$1" in
  image) exit 0 ;;
  run) exec "{sys.executable}" "{ROOT}/scripts/set_password.py" "{sec}/owner_password_hash" --phrase-seule ;;
  compose) [[ "$*" == *"ps engine"* ]] && echo "nelyqor-engine-1  Up 3 seconds (healthy)"; exit 0 ;;
esac
""")
    (bin_ / "docker").chmod(0o755)
    env = {**os.environ, "PATH": f"{bin_}:{os.environ['PATH']}", "NELYQOR_SECRETS_DIR": str(sec),
           "NELYQOR_UPDATE_STATE": str(state), "PYTHONPATH": str(ROOT), "NELYQOR_ROLE": "lab"}
    return sec, state, env


def _lancer(env: dict[str, str], *args: str, saisie: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.run(["bash", str(SCRIPT), *args], input=saisie, capture_output=True, text=True, env=env,
                          timeout=120, cwd=ROOT, check=False)


def _cle(sec: Path) -> tuple[str, str]:
    return (sec / "owner_command_key").read_text().strip(), (sec / "owner_command_salt").read_text().strip()


def test_reinitialisation_complete_sans_jamais_ecrire_la_phrase(tmp_path):
    sec, state, env = _monter(tmp_path)
    cle0, sel0 = _cle(sec)
    r = _lancer(env, saisie=f"{NOUVELLE}\n{NOUVELLE}\n")
    assert r.returncode == 0, r.stdout + r.stderr
    cle1, sel1 = _cle(sec)
    assert sel1 != sel0 and cle1 != cle0
    assert cle1 == derive_key(NOUVELLE, sel1).hex()          # la NOUVELLE phrase signe désormais
    assert "Nelyqor Trading — Phrase secrète de confirmation" in r.stdout
    # droits : clé 600 / sel 644, propriétaire = utilisateur du moteur
    assert stat.S_IMODE((sec / "owner_command_key").stat().st_mode) == 0o600
    assert stat.S_IMODE((sec / "owner_command_salt").stat().st_mode) == 0o644
    assert (sec / "owner_command_key").stat().st_uid == 10001
    # copie de sécurité de l'ANCIENNE clé dérivée (jamais de phrase), root 600
    copies = list((state / "phrase").glob("*/owner_command_key"))
    assert len(copies) == 1 and copies[0].read_text().strip() == cle0
    assert stat.S_IMODE(copies[0].stat().st_mode) == 0o600
    # journal daté, sans secret
    log = (state / "securite.log").read_text()
    assert "réinitialisée" in log and cle1 not in log and cle0 not in log
    # la phrase n'apparaît NULLE PART : sortie, journal, fichiers écrits
    for f in [*tmp_path.rglob("*")]:
        if f.is_file():
            assert NOUVELLE not in f.read_text(errors="ignore") and ANCIENNE not in f.read_text(errors="ignore"), f
    assert NOUVELLE not in r.stdout + r.stderr
    # le moteur est recréé (il ne lit sa clé qu'au démarrage)
    assert "compose up -d --force-recreate engine" in (tmp_path / "docker.log").read_text()


def test_annuler_revient_a_la_phrase_precedente(tmp_path):
    sec, state, env = _monter(tmp_path)
    avant = _cle(sec)
    assert _lancer(env, saisie=f"{NOUVELLE}\n{NOUVELLE}\n").returncode == 0
    assert _cle(sec) != avant
    r = _lancer(env, "--annuler")
    assert r.returncode == 0, r.stdout + r.stderr
    assert _cle(sec) == avant
    assert "retour à la phrase précédente" in (state / "securite.log").read_text()


@pytest.mark.parametrize("saisie", ["trop courte\ntrop courte\n", f"{NOUVELLE}\n{NOUVELLE} différente\n"])
def test_saisie_refusee_ne_change_rien(tmp_path, saisie):
    sec, _, env = _monter(tmp_path)
    avant = _cle(sec)
    r = _lancer(env, saisie=saisie)
    assert r.returncode != 0 and "AUCUNE modification" in r.stderr
    assert _cle(sec) == avant


def test_phrase_egale_au_mot_de_passe_refusee(tmp_path):
    sec, _, env = _monter(tmp_path)
    avant = _cle(sec)
    r = _lancer(env, saisie=f"{MDP}\n{MDP}\n")  # 22 caractères : assez longue, mais identique au mot de passe
    assert r.returncode != 0 and "AUCUNE modification" in r.stderr and _cle(sec) == avant


def test_verifier_ne_modifie_rien(tmp_path):
    sec, state, env = _monter(tmp_path)
    avant = _cle(sec)
    r = _lancer(env, "--verifier")
    assert r.returncode == 0 and "rien n'a été modifié" in r.stdout
    assert _cle(sec) == avant and not (state / "phrase").exists()


def test_sans_root_refuse():
    r = subprocess.run(["bash", "-c", f"id() {{ echo 1000; }}; export -f id; bash {SCRIPT}"], capture_output=True,
                       text=True, cwd=ROOT, check=False, timeout=30)
    assert r.returncode != 0 and "sudo" in r.stderr

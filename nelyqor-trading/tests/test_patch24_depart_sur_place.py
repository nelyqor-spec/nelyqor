"""PATCH 24 — nouveau départ SUR PLACE : `mise_a_jour.sh --appliquer --nouveau-depart` sur une version DÉJÀ en service.

Avant : le script refusait (« déjà à jour : nouveau départ NON appliqué ») quand la version cible était celle en service.
Maintenant : départ sur place, sans construction ni changement d'image, avec exactement les mêmes garanties
(drapeau du réel, sauvegarde vérifiée AVANT, image conservée, refus d'un second départ, retours automatiques).
Vrai dépôt git, Docker simulé (fixture de la phase 8)."""
from __future__ import annotations

import json

from tests.test_patch22_nouveau_depart import DEPART_JSON, _avec_depart
from tests.test_phase8_mise_a_jour import COMPOSE_OK, commit, head, run
from tests.test_phase8_mise_a_jour import env as env  # noqa: F401,PLC0414 — fixture réutilisée

MARQUEUR = "nouveau_depart.json"


def _installe_version_avec_config(e) -> str:
    """Installe (mise à jour ordinaire) une version qui contient config/nouveau_depart.json, puis remet les journaux
    du faux Docker à zéro : la situation du VPS (version déjà en service, aucun départ encore appliqué)."""
    v = commit(e["up"], "v3 avec config", {"version": "3", "config/nouveau_depart.json": DEPART_JSON})
    r = run(e, "--appliquer")
    assert r.returncode == 0 and head(e) == v, r.stdout + r.stderr
    assert not (e["tmp"] / "departs.log").exists() and not (e["state"] / MARQUEUR).exists()
    (e["tmp"] / "docker.log").write_text("")
    return v


def _builds(e) -> list[str]:
    return [ligne for ligne in (e["tmp"] / "docker.log").read_text().splitlines()
            if ligne.startswith("build") or ":candidat" in ligne]


def test_sans_option_une_version_en_service_reste_deja_a_jour(env):  # noqa: F811
    _avec_depart(env)
    v = _installe_version_avec_config(env)
    r = run(env, "--appliquer")
    assert r.returncode == 0 and "déjà à jour" in r.stdout and head(env) == v
    assert not (env["tmp"] / "departs.log").exists() and not (env["state"] / MARQUEUR).exists()
    assert (env["tmp"] / "docker.log").read_text() == ""   # rien arrêté, rien construit, rien sauvegardé


def test_depart_sur_place_une_seule_fois(env):  # noqa: F811
    _avec_depart(env)
    v = _installe_version_avec_config(env)
    r = run(env, "--appliquer", "--nouveau-depart")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "nouveau départ SUR PLACE" in r.stdout and "NOUVEAU DÉPART « depart-500-2026-12 » enregistré" in r.stdout
    assert head(env) == v                                                 # même code
    assert _builds(env) == []                                             # aucune construction, même image
    log = (env["tmp"] / "docker.log").read_text()
    assert f"tag nelyqor-trading:local nelyqor-trading:version-{v[:12]}" in log   # image en service conservée
    assert log.index("compose logs --no-color --timestamps engine api") < log.index("compose stop engine api")
    assert log.index("compose stop engine api") < log.index("compose up")
    assert "down" not in log                                              # aucun volume supprimé
    assert (env["tmp"] / "departs.log").read_text().count("depart") == 1
    mark = json.loads((env["state"] / MARQUEUR).read_text())
    assert mark["id"] == "depart-500-2026-12" and mark["capital_eur"] == "500"
    assert mark["commit"] == v and mark["sauvegarde_avant"] == str(env["save"])
    hist = (env["state"] / "versions.log").read_text()
    assert f"\t{v[:12]}\t{v[:12]}\tok-nouveau-depart\t{env['save']}" in hist
    # double protection : un second départ (sur place ou avec une nouvelle version) est TOUJOURS refusé
    r = run(env, "--appliquer", "--nouveau-depart")
    assert r.returncode == 1 and "déjà appliqué" in r.stdout and head(env) == v
    commit(env["up"], "v4", {"version": "4"})
    r = run(env, "--appliquer", "--nouveau-depart")
    assert r.returncode == 1 and "déjà appliqué" in r.stdout and head(env) == v
    assert (env["tmp"] / "departs.log").read_text().count("depart") == 1


def test_depart_sur_place_sauvegarde_en_echec_rien_n_est_fait(env):  # noqa: F811
    _avec_depart(env)
    v = _installe_version_avec_config(env)
    env["env"]["NELYQOR_UPDATE_BACKUP_CMD"] = str(env["tmp"] / "bin" / "sauvegarde_en_echec")
    r = run(env, "--appliquer", "--nouveau-depart")
    assert r.returncode == 1 and "sauvegarde en échec" in r.stdout and head(env) == v
    assert not (env["tmp"] / "departs.log").exists() and not (env["state"] / MARQUEUR).exists()
    assert "compose stop" not in (env["tmp"] / "docker.log").read_text()   # moteur jamais arrêté
    assert "\trefus-sauvegarde" in (env["state"] / "versions.log").read_text()


def test_depart_sur_place_refuse_par_le_script_version_relancee_donnees_inchangees(env):  # noqa: F811
    _avec_depart(env, code=2)   # ex. moteur encore vivant, mode réel, ordre réel ouvert : refus de depart.py
    v = _installe_version_avec_config(env)
    r = run(env, "--appliquer", "--nouveau-depart")
    assert r.returncode == 1 and "REFUS : test" in r.stdout and head(env) == v
    assert "rétablie, données inchangées" in r.stdout
    assert not (env["state"] / MARQUEUR).exists()
    assert not (env["tmp"] / "restaurations.log").exists()    # rien à restaurer : la base n'a pas été touchée
    log = (env["tmp"] / "docker.log").read_text()
    assert log.index("compose stop engine api") < log.rindex("compose up")   # services relancés
    assert f"tag nelyqor-trading:version-{v[:12]} nelyqor-trading:local" in log
    assert "\trefus-nouveau-depart\t" in (env["state"] / "versions.log").read_text()
    assert _builds(env) == []


def test_depart_sur_place_puis_echec_de_sante_restaure_la_sauvegarde(env):  # noqa: F811
    """Le départ « réussit » mais le moteur ne redémarre pas sainement : moteur et API arrêtés, sauvegarde faite
    JUSTE AVANT restaurée, version relancée ; aucun marqueur (le départ pourra être retenté)."""
    v = _installe_version_avec_config(env)
    app = env["srv"] / "app"
    d = env["tmp"] / "bin"
    # le faux départ « abîme » l'installation (fichier non suivi CASSE : santé KO) ; la fausse restauration la répare
    (d / "depart").write_text(f'#!/usr/bin/env bash\necho depart >> {env["tmp"]}/departs.log\ntouch {app}/CASSE\n'
                              'echo "DEPART_JSON {\\"id\\": \\"depart-500-2026-12\\", \\"capital_eur\\": \\"500\\"}"\n')
    (d / "depart").chmod(0o755)
    (d / "restaurer").write_text(f'#!/usr/bin/env bash\necho "$1" >> {env["tmp"]}/restaurations.log\nrm -f {app}/CASSE\n')
    env["env"]["NELYQOR_UPDATE_DEPART_CMD"] = str(d / "depart")
    env["env"]["NELYQOR_UPDATE_DEPART_PAUSE_S"] = "0"
    r = run(env, "--appliquer", "--nouveau-depart")
    assert r.returncode == 1, r.stdout + r.stderr
    assert "ÉCHEC du contrôle de santé" in r.stdout and head(env) == v
    assert (env["tmp"] / "restaurations.log").read_text().strip() == str(env["save"])   # données d'avant rétablies
    assert not (env["state"] / MARQUEUR).exists()
    hist = (env["state"] / "versions.log").read_text()
    assert "\techec-retour-auto-ok\t" in hist and "ok-nouveau-depart" not in hist
    log = (env["tmp"] / "docker.log").read_text()
    # arrêt AVANT la restauration de la base, puis relance
    assert log.count("compose stop engine api") >= 2 and _builds(env) == []


def test_depart_sur_place_refuse_si_la_version_en_service_n_a_pas_de_configuration(env):  # noqa: F811
    _avec_depart(env)
    v = head(env)   # v1 : pas de config/nouveau_depart.json
    r = run(env, "--appliquer", "--nouveau-depart")
    assert r.returncode == 1 and "config/nouveau_depart.json" in r.stdout and head(env) == v
    assert not (env["tmp"] / "departs.log").exists()


def test_depart_sur_place_refuse_si_le_reel_est_active_par_defaut(env):  # noqa: F811
    _avec_depart(env)
    mauvais = COMPOSE_OK.replace(":-false", ":-true")
    v = commit(env["up"], "v3 réel", {"version": "3", "compose.yaml": mauvais, "config/nouveau_depart.json": DEPART_JSON})
    # installation forcée de cette version (git direct, comme si elle était déjà en service)
    import subprocess
    subprocess.run(["git", "fetch", "-q", "origin", "main"], cwd=env["srv"], check=True)
    subprocess.run(["git", "checkout", "-q", "--detach", v], cwd=env["srv"], check=True)
    r = run(env, "--appliquer", "--nouveau-depart")
    assert r.returncode == 1 and "drapeau du réel" in r.stdout
    assert not (env["tmp"] / "departs.log").exists() and not (env["state"] / MARQUEUR).exists()

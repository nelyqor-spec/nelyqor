"""Version 2026.12 — accueil avec UN SEUL portefeuille principal ; portefeuilles expérimentaux isolés (onglet IA)."""
from __future__ import annotations

import json
import time
from pathlib import Path

import pytest
import yaml

FE = Path(__file__).resolve().parents[1] / "frontend"
ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def api(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from backend.api.app import create_app
    from backend.api.auth import AuthManager, hash_password
    from backend.core.config import Settings
    from backend.storage.channels import DisplayPublisher, open_command_writer
    from backend.storage.db import Database
    s = Settings(db_path=tmp_path / "e.db", role="api", secrets_dir=tmp_path, cookie_secure=True)
    db = Database(s.db_path)
    DisplayPublisher(db, s.display_file, lambda: 1).publish(force=True)
    open_command_writer(s.commands_file).close()
    monkeypatch.setenv("NELYQOR_ESSAI_DIR", str(tmp_path / "essai"))
    pw = "un-mot-de-passe-solide-42"
    c = TestClient(create_app(s, AuthManager(hash_password(pw))), base_url="https://t")
    return c, pw, tmp_path


def test_accueil_un_seul_portefeuille_principal():
    js = (FE / "app.js").read_text()
    acc = js.split("  async accueil() {")[1].split("\n  async ")[0]
    assert "portefeuillePrincipal(pp, pf, reel)" in acc
    assert "lignePf" not in js and "vueEnsemble" not in js                    # plus de liste de portefeuilles
    assert acc.count('id="capital-card"') == 0 and js.count('id="capital-card"') == 1
    carte = js.split("function portefeuillePrincipal")[1].split("\n}\n")[0]
    for k in ("Capital FICTIF total", "Capital disponible", "Investissements en cours", "pnlRows(pf", "graphePf(",
              "periodesPf()", "Frais cumulés", "rendementRows(pf", "n'existent pas"):  # PATCH 23 : deux rendements nommés
        assert k in carte, k
    assert 'data-inv="principal"' in acc and "Historique des investissements" in acc
    assert "positionsCard(pf, mk)" in acc and "alertsCard(" in acc and "btn-stop" in acc
    assert "/api/essai" not in acc                                            # aucun résultat d'essai sur l'accueil


def test_onglet_ia_experimentaux_et_archives_jamais_additionnes():
    js = (FE / "app.js").read_text()
    ia = js.split("  async ia() {")[1].split("\n  async ")[0]
    assert 'api("/api/essai")' in ia and "iaExperimentaux(es)" in ia and "iaArchives(rp)" in ia
    f = js.split("function iaExperimentaux")[1].split("\nfunction ")[0]
    assert "Portefeuilles expérimentaux" in f and "isolés" in f
    pf = js.split("  async portefeuilles() {")[1].split("\n  async ")[0]
    assert 'x.cle === "principal"' in pf and "r.archives" not in pf           # page détail : principal seul


def test_compose_api_lit_l_essai_en_lecture_seule():
    c = yaml.safe_load((ROOT / "compose.yaml").read_text())
    assert "essai_data:/essai:ro" in c["services"]["api"]["volumes"]
    assert not any(v.startswith("essai_data") and not v.endswith(":ro") for v in c["services"]["api"]["volumes"])
    assert "essai_data:/essai" not in " ".join(c["services"]["engine"].get("volumes", []))  # le moteur ne lit pas


def test_api_essai_isole_et_non_additionne(api):
    c, pw, tmp = api
    assert c.get("/api/essai").status_code == 401
    c.post("/api/login", json={"password": pw})
    r = c.get("/api/essai").json()
    assert r["disponible"] is False and r["additionne_au_principal"] is False and r["portefeuilles"] == []
    p0 = c.get("/api/portefeuilles?periode=24h").json()
    (tmp / "essai").mkdir()
    now = int(time.time() * 1000)
    (tmp / "essai" / "etat.json").write_text(json.dumps({
        "t_ms": now - 3000, "simulation": True, "trading_reel": False, "marches": ["BTC-EUR"],
        "bras": [{"nom": "MS_pre_500", "capital": "500", "valeur": "512.30", "resultat": "12.30", "tresorerie": "400",
                  "achats": 2, "ventes": 1, "frais_eur": "0.75", "positions": ["BTC-EUR"], "demarrages": 3,
                  "secret_interne": "x"}],
        "mesures": {"cycles": 9, "surveillance_s": 1}}))
    r = c.get("/api/essai").json()
    assert r["disponible"] and not r["perime"] and r["age_ms"] >= 3000 and r["isole"] is True
    b = r["portefeuilles"][0]
    assert b["methode"] == "MS_pre" and b["valeur"] == "512.30" and b["positions"] == ["BTC-EUR"]
    assert "secret_interne" not in b                                          # liste blanche de champs
    p1 = c.get("/api/portefeuilles?periode=24h").json()                       # principal inchangé : aucune addition
    assert [x["cle"] for x in p1["portefeuilles"]] == ["principal"]
    assert p1["total"]["capital_initial_eur"] == p0["total"]["capital_initial_eur"]
    assert p1["total"]["valeur_eur"] == p0["total"]["valeur_eur"]


def test_numero_de_version_officielle(api):
    from backend.version import VERSION
    c, _pw, _tmp = api
    assert VERSION == "2026.12.0" and c.get("/api/health").json()["version"] == VERSION
    assert 'version = "2026.12.0"' in (ROOT / "pyproject.toml").read_text()
    assert (ROOT / "docs" / "VERSION_2026_12.md").exists()


@pytest.mark.skipif(__import__("shutil").which("openssl") is None, reason="openssl requis")
def test_sauvegarde_et_restauration_des_portefeuilles_experimentaux(tmp_path):
    import os
    import sqlite3
    import subprocess

    from backend.storage.db import Database

    def sh(script, env, *a):
        return subprocess.run(["bash", str(ROOT / "scripts" / script), *a], env={**os.environ, **env},
                              capture_output=True, text=True, timeout=120)
    vol = tmp_path / "volumes"
    eng_d, st_d, es_d = (vol / f"nelyqor_{v}" / "_data" for v in ("engine_data", "engine_state", "essai_data"))
    for d in (eng_d, st_d, es_d / "bras" / "M1_100"):
        d.mkdir(parents=True)
    Database(eng_d / "engine.db").close()
    (st_d / "etat_moteur.json").write_text("{}")
    b = sqlite3.connect(es_d / "bras" / "M1_100" / "essai.db")
    b.execute("PRAGMA journal_mode=WAL")
    b.execute("CREATE TABLE fills(v)")
    b.execute("INSERT INTO fills VALUES ('achat-1')")
    b.commit()                                     # base OUVERTE en WAL (service en marche) : copie cohérente exigée
    (es_d / "etat.json").write_text('{"bras": []}')
    pw = tmp_path / "pass"
    pw.write_text("phrase-de-test-factice")
    env = {"NELYQOR_VOLUMES_DIR": str(vol), "NELYQOR_BACKUP_PASS_FILE": str(pw), "NELYQOR_RESTORE_OWNER": "-"}
    dest = tmp_path / "bk"
    r = sh("backup.sh", env, str(dest))
    assert r.returncode == 0, r.stderr
    assert len(list(dest.glob("essai-*.tar.enc"))) == 1 and len(list(dest.glob("essai-*.tar.enc.hmac"))) == 1
    b.close()
    (es_d / "bras" / "M1_100" / "essai.db").unlink()                         # perte des données d'essai
    r = sh("restore.sh", env, str(next(dest.glob("engine-*.db.enc"))))
    assert r.returncode == 0, r.stderr
    c = sqlite3.connect(es_d / "bras" / "M1_100" / "essai.db")
    assert c.execute("SELECT v FROM fills").fetchall() == [("achat-1",)]
    assert (es_d / "etat.json").exists() and list(vol.glob("nelyqor_essai_data/essai-avant-restauration.*.tar"))
    # sans volume d'essai : la sauvegarde du moteur reste valable (facultatif, jamais bloquant)
    import shutil
    shutil.rmtree(es_d)
    r = sh("backup.sh", env, str(tmp_path / "bk2"))
    assert r.returncode == 0 and not list((tmp_path / "bk2").glob("essai-*"))

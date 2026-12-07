"""PATCH 22 — nouveau départ UNIQUE de la simulation à 500 € : archive séparée, remise à zéro du portefeuille actif,
conservation des connaissances, du réel, des identifiants et des réglages, aucune réapparition après redémarrage,
jamais deux fois, jamais sans l'option explicite de la mise à jour. Bases de TEST isolées."""
from __future__ import annotations

import json
import sqlite3
import subprocess
import sys
from decimal import Decimal as D
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend.api.app import create_app
from backend.api.auth import AuthManager, hash_password
from backend.core import depart
from backend.core.clock import FakeClock
from backend.core.config import Settings
from backend.execution.engine import OrderRequest
from backend.storage.channels import DisplayPublisher
from backend.storage.db import Database
from tests.test_patch11_synchro import PW, T, _fill
from tests.test_phase8_mise_a_jour import commit, head, run
from tests.test_phase8_mise_a_jour import env as env  # noqa: F401,PLC0414 — fixture réutilisée
from tests.test_resilience import make_engine

ROOT = Path(__file__).resolve().parents[1]
CFG = {"id": "depart-test", "capital_eur": "500"}


def _peupler(db: Database) -> None:
    """Ancien portefeuille de simulation + réel + connaissances + identifiants + réglages."""
    db.kv_set("engine_heartbeat", {"mode": "simulation", "ts": T - 3_600_000}, T)
    _fill(db, "b1", T - 9_000_000, "BTC-EUR", "buy", "0.001", "60000", "0.15")
    _fill(db, "s1", T - 8_000_000, "BTC-EUR", "sell", "0.0005", "61000", "0.08")
    db.exec("INSERT INTO fills(id,ts,market,side,amount,price,fee,fee_currency,fee_eur,taker,mode) VALUES"
            "('r1',?,'ETH-EUR','buy','0.01','3000','0.07','EUR','0.07',1,'real')", (T - 7_000_000,))
    db.exec("INSERT INTO intents(id,ts,mode,market,side,order_type,amount,status,client_order_id) VALUES"
            "('i1',?,'simulation','SOL-EUR','buy','limit','0.1','new','c1')", (T,))
    db.exec("INSERT INTO intents(id,ts,mode,market,side,order_type,amount,status,client_order_id) VALUES"
            "('ir',?,'real','ETH-EUR','buy','market','0.01','filled','cr')", (T,))
    db.exec("INSERT INTO external_flows(id,ts,mode,kind,symbol,amount,value_eur,source,identified) VALUES"
            "('a1',?,'simulation','deposit','EUR','400','400','apport_fictif',1)", (T - 5_000_000,))
    db.exec("INSERT INTO equity_snapshots VALUES(?,?,?,?,?)", (T - 120_000, "simulation", "531.20", "500.90", "30.30"))
    db.exec("INSERT INTO equity_snapshots VALUES(?,?,?,?,?)", (T - 120_000, "real", "30", "0", "30"))
    db.exec("INSERT INTO balances VALUES(?,?,?,?,?)", (T, "simulation", "EUR", "500.9", "0"))
    db.exec("INSERT INTO decisions(id,ts,mode,market,strategy,action,accepted,reasons,details) VALUES"
            "('d1',?,'simulation','BTC-EUR','momentum','acheter',1,'[]','{}')", (T - 9_000_000,))
    db.exec("INSERT INTO decisions(id,ts,mode,market,strategy,action,accepted,reasons,details) VALUES"
            "('d2',?,'real','ETH-EUR','momentum','acheter',1,'[]','{}')", (T - 7_000_000,))
    db.exec("INSERT INTO apprentissage(id,source,cle,marche,ts,resultat,details) VALUES"
            "('ap1','signal','momentum','BTC-EUR',?,0.01,'{}')", (T,))
    db.exec("INSERT INTO candles VALUES('BTC-EUR','1h',?,'1','2','0.5','1.5','10',?,'rest')", (T - 3_600_000, T))
    db.exec("INSERT INTO notifications(id,ts,severity,kind,dedup_key,message,sent) VALUES('n1',?,'info','x','x','m',1)", (T,))
    db.exec("INSERT INTO opportunites(id,ts,marche,origine,statut,mode,score,conditions,raisons) VALUES"
            "('o1',?,'BTC-EUR','adaptatif/a','observe','simulation',1,'{}','[]')", (T,))
    for k, v in {"position_meta_simulation": {"BTC-EUR": {"stop": "59000"}},
                 "protections_simulation": {"BTC-EUR": {"protege": True}},
                 "theses_simulation": {"BTC-EUR|1": {}}, "derniers_achats_simulation": {"BTC-EUR": {"ts": 1}},
                 "bilan_simulation": {"x": 1}, "retour_experience": {"x": 1},
                 "positions_ouvertures": [{"mode": "simulation", "marche": "BTC-EUR"}, {"mode": "real", "marche": "ETH-EUR"}],
                 "position_meta_real": {"ETH-EUR": {"stop": "2900"}},
                 "passkeys": [{"id": "cle-iphone"}], "profil_strategie": {"profil": "prudent"},
                 "baleines_mode": "observation", "used_command_nonces": ["n"]}.items():
        db.kv_set(k, v, T)


def _compte(db: Database, sql: str, *a: object) -> int:
    return int(db.one(sql, a)["n"])


def test_depart_archive_puis_remise_a_zero_en_conservant_le_reste(tmp_path):
    db = Database(tmp_path / "engine.db")
    _peupler(db)
    avant = {t: _compte(db, f"SELECT COUNT(*) n FROM {t}") for t in ("fills", "intents", "decisions", "candles")}  # noqa: S608
    aff = tmp_path / "affichage.db"
    DisplayPublisher(db, aff, lambda: T).publish(force=True)
    db.close()

    rec = depart.appliquer(tmp_path / "engine.db", CFG, "abc123def456", T, tmp_path / "archives", aff)
    db = Database(tmp_path / "engine.db")
    # portefeuille de simulation remis à zéro
    for t in depart.TABLES_PORTEFEUILLE + depart.TABLES_DECISIONS:
        assert _compte(db, f"SELECT COUNT(*) n FROM {t} WHERE mode='simulation'") == 0, t  # noqa: S608
    for k in ("position_meta_simulation", "protections_simulation", "theses_simulation", "derniers_achats_simulation",
              "bilan_simulation", "retour_experience"):
        assert db.kv_get(k) is None, k
    assert db.kv_get("positions_ouvertures") == [{"mode": "real", "marche": "ETH-EUR"}]
    # réel, connaissances, marché, identifiants, réglages, notifications, journal : intacts
    assert _compte(db, "SELECT COUNT(*) n FROM fills WHERE mode='real'") == 1
    assert _compte(db, "SELECT COUNT(*) n FROM intents WHERE mode='real'") == 1
    assert _compte(db, "SELECT COUNT(*) n FROM equity_snapshots WHERE mode='real'") == 1
    assert _compte(db, "SELECT COUNT(*) n FROM decisions WHERE mode='real'") == 1
    for t in ("apprentissage", "candles", "notifications", "opportunites"):
        assert _compte(db, f"SELECT COUNT(*) n FROM {t}") == 1, t  # noqa: S608
    assert db.kv_get("passkeys") == [{"id": "cle-iphone"}] and db.kv_get("profil_strategie") == {"profil": "prudent"}
    assert db.kv_get("position_meta_real") and db.kv_get("baleines_mode") == "observation"
    assert db.kv_get("used_command_nonces") == ["n"]
    # date, capital et version enregistrés ; audit
    d = db.kv_get(depart.CLE)
    assert d["capital_eur"] == "500" and d["version_moteur"] == "abc123def456" and d["ts_ms"] == T
    assert d["date_utc"].endswith("Z") and d["lignes_supprimees"]["fills"] == 2
    assert db.kv_get(depart.CLE_HISTORIQUE) == [d] and rec == d
    assert depart.capital_initial(db, D("100")) == D("500")
    assert db.one("SELECT action FROM audit ORDER BY id DESC LIMIT 1")["action"] == "nouveau départ de la simulation"
    # archive séparée, complète et contrôlée
    arch = Path(d["archive"])
    assert arch.parent == tmp_path / "archives" and arch.exists()
    a = sqlite3.connect(arch)
    for t, n in avant.items():
        assert a.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] == n, t  # noqa: S608
    assert a.execute("SELECT COUNT(*) FROM fills WHERE mode='simulation'").fetchone()[0] == 2
    a.close()
    man = json.loads(next((tmp_path / "archives").glob("*.manifeste.json")).read_text())
    assert man["sha256"] == depart._sha256(arch) == d["archive_sha256"] and man["integrite"] == "ok"
    # copie d'affichage vidée (reconstruite par le moteur) : aucune ancienne ligne
    c = sqlite3.connect(aff)
    assert c.execute("SELECT COUNT(*) FROM fills").fetchone()[0] == 0
    assert c.execute("SELECT COUNT(*) FROM kv").fetchone()[0] == 0
    c.close()


def test_jamais_deux_fois_et_refus_sans_modification(tmp_path):
    db = Database(tmp_path / "engine.db")
    _peupler(db)
    db.close()
    depart.appliquer(tmp_path / "engine.db", CFG, "v1", T, tmp_path / "archives")
    db = Database(tmp_path / "engine.db")
    _fill(db, "n1", T + 1000, "BTC-EUR", "buy", "0.001", "60000", "0.15")   # nouvelle simulation après le départ
    db.close()
    with pytest.raises(depart.DepartRefuse, match="déjà appliqué"):
        depart.appliquer(tmp_path / "engine.db", CFG, "v2", T + 10**7, tmp_path / "archives")
    db = Database(tmp_path / "engine.db")
    assert _compte(db, "SELECT COUNT(*) n FROM fills WHERE mode='simulation'") == 1   # rien n'a été effacé
    assert len(db.kv_get(depart.CLE_HISTORIQUE)) == 1 and len(list((tmp_path / "archives").glob("*.db"))) == 1


@pytest.mark.parametrize("cas", ["battement_recent", "mode_reel", "ordre_reel_ouvert"])
def test_refus_moteur_en_marche_ou_reel(tmp_path, cas):
    db = Database(tmp_path / "engine.db")
    _peupler(db)
    if cas == "battement_recent":
        db.kv_set("engine_heartbeat", {"mode": "simulation", "ts": T - 2_000}, T)
    elif cas == "mode_reel":
        db.kv_set("engine_heartbeat", {"mode": "real", "ts": T - 3_600_000}, T)
    else:
        db.exec("UPDATE intents SET status='new' WHERE id='ir'")
    db.close()
    with pytest.raises(depart.DepartRefuse):
        depart.appliquer(tmp_path / "engine.db", CFG, "v1", T, tmp_path / "archives")
    db = Database(tmp_path / "engine.db")
    assert _compte(db, "SELECT COUNT(*) n FROM fills WHERE mode='simulation'") == 2 and db.kv_get(depart.CLE) is None
    assert not (tmp_path / "archives").exists() or not list((tmp_path / "archives").glob("*.db"))


@pytest.mark.parametrize("cfg", [{"id": "", "capital_eur": "500"}, {"id": "a b", "capital_eur": "500"},
                                 {"id": "x", "capital_eur": "-1"}, {"id": "x", "capital_eur": "abc"},
                                 {"id": "x", "capital_eur": "NaN"}])
def test_configuration_invalide_refusee(tmp_path, cfg):
    p = tmp_path / "c.json"
    p.write_text(json.dumps(cfg))
    with pytest.raises(depart.DepartRefuse):
        depart.lire_config(p)


def test_configuration_du_depot_500_eur():
    cfg = depart.lire_config(ROOT / "config" / "nouveau_depart.json")
    assert cfg["capital_eur"] == "500" and cfg["id"] == "depart-500-2026-12"


async def test_moteur_redemarre_a_500_sans_ancienne_position(tmp_path):
    clock = FakeClock(T)
    eng, db = make_engine(tmp_path, clock)
    await eng.step()
    st = eng.states["BTC-EUR"]
    r = await eng.exec.submit(OrderRequest("BTC-EUR", "buy", "market", amount_quote=D(20),
                                           check=eng._check(st, "buy", D(20), True, D(100), D(100), D(20), "simulation")),
                              D(100))
    assert r.accepted and eng.held_positions("simulation")
    await eng.step()
    assert db.kv_get("protections_simulation")
    disp = eng.s.display_file
    db.close()
    clock.advance(120_000)   # moteur arrêté : battement vieilli
    depart.appliquer(tmp_path / "e.db", CFG, "commit-test", clock.now_ms(), tmp_path / "archives", disp)
    for _ in range(2):        # deux redémarrages successifs : rien ne réapparaît
        clock.advance(10_000)
        eng, db = make_engine(tmp_path, clock)
        await eng.step()
        assert eng.held_positions("simulation") == {}
        assert eng.paper.available == {"EUR": D("500")} and not eng.paper.in_order.get("BTC")
        assert eng._ledger("simulation").s.cash["EUR"] == D("500")
        assert "BTC-EUR" not in (db.kv_get("protections_simulation") or {})
        assert D(db.one("SELECT equity_eur FROM equity_snapshots WHERE mode='simulation' ORDER BY ts DESC LIMIT 1")
                 ["equity_eur"]) == D("500")
        assert db.kv_get(depart.CLE)["version_moteur"] == "commit-test"
        db.close()


def test_api_affiche_500_et_le_depart(tmp_path):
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
    assert pf["capital_initial_eur"] == "500" and pf["apports_nets_eur"] == "0"
    assert pf["equity_eur"] == "500" and D(pf["frais_eur"]) == 0 and not pf["positions_detail"]
    assert pf["nouveau_depart"] == {"id": "depart-test", "date_utc": "2026-02-02T02:40:00Z", "ts_ms": T,
                                    "capital_eur": "500", "version_moteur": "abc123"}
    assert "archive" not in json.dumps(pf["nouveau_depart"])


def test_cli_verifier_ne_modifie_rien_et_refus_code_2(tmp_path):
    db = Database(tmp_path / "engine.db")
    _peupler(db)
    db.kv_set("engine_heartbeat", {"mode": "real", "ts": T}, T)
    db.close()
    cmd = [sys.executable, str(ROOT / "scripts" / "nouveau_depart.py")]
    r = subprocess.run([*cmd, "verifier"], capture_output=True, text=True, check=False)
    assert r.returncode == 0 and '"capital_eur": "500"' in r.stdout
    r = subprocess.run([*cmd, "appliquer", "--db", str(tmp_path / "engine.db"), "--affichage", str(tmp_path / "x.db")],
                       capture_output=True, text=True, check=False)
    assert r.returncode == 2 and r.stdout.startswith("REFUS")


def test_le_moteur_ne_reinitialise_jamais_seul():
    """Aucun chemin automatique : seul scripts/nouveau_depart.py (appelé par mise_a_jour.sh --nouveau-depart) appelle
    `appliquer`. Le moteur, l'API et la sauvegarde automatique ne l'importent pas."""
    appelants = [p for p in (ROOT / "backend").rglob("*.py") if "depart.appliquer" in p.read_text()
                 or "import appliquer" in p.read_text()]
    assert appelants == []
    assert "nouveau_depart.py appliquer" in (ROOT / "scripts" / "mise_a_jour.sh").read_text()
    for f in ("sauvegarde_auto.sh", "install_serveur.sh", "restore.sh", "maj_agent.py"):
        assert "nouveau_depart" not in (ROOT / "scripts" / f).read_text(), f


# ---------------------------------------------------------------- mise à jour (dépôt git réel, Docker simulé)

DEPART_JSON = json.dumps({"id": "depart-500-2026-12", "capital_eur": "500"})


def _avec_depart(e, code: int = 0) -> None:
    sortie = 'echo "DEPART_JSON {\\"id\\": \\"depart-500-2026-12\\", \\"capital_eur\\": \\"500\\"}"' if code == 0 else 'echo "REFUS : test"'
    f = e["tmp"] / "bin" / "depart"
    f.write_text(f'#!/usr/bin/env bash\necho depart >> {e["tmp"]}/departs.log\n{sortie}\nexit {code}\n')
    f.chmod(0o755)
    e["env"]["NELYQOR_UPDATE_DEPART_CMD"] = str(f)
    e["env"]["NELYQOR_UPDATE_DEPART_PAUSE_S"] = "0"


def test_maj_ordinaire_ne_fait_jamais_de_depart(env):  # noqa: F811
    _avec_depart(env)
    commit(env["up"], "v3 avec config", {"version": "3", "config/nouveau_depart.json": DEPART_JSON})
    r = run(env, "--appliquer")
    assert r.returncode == 0, r.stdout + r.stderr
    assert not (env["tmp"] / "departs.log").exists() and not (env["state"] / "nouveau_depart.json").exists()


def test_maj_avec_depart_une_seule_fois(env):  # noqa: F811
    _avec_depart(env)
    v3 = commit(env["up"], "v3", {"version": "3", "config/nouveau_depart.json": DEPART_JSON})
    r = run(env, "--appliquer", "--nouveau-depart")
    assert r.returncode == 0, r.stdout + r.stderr
    assert head(env) == v3 and "NOUVEAU DÉPART « depart-500-2026-12 » enregistré" in r.stdout
    log = (env["tmp"] / "docker.log").read_text()
    assert "compose stop engine api" in log and "down" not in log
    # PATCH 23 : journaux des conteneurs conservés AVANT leur arrêt et leur recréation
    assert log.index("compose logs --no-color --timestamps engine api") < log.index("compose stop engine api")
    assert list(env["state"].glob("journaux-avant-depart-500-2026-12-*.log.gz"))
    mark = json.loads((env["state"] / "nouveau_depart.json").read_text())
    assert mark["id"] == "depart-500-2026-12" and mark["commit"] == v3 and mark["sauvegarde_avant"] == str(env["save"])
    assert "\tok-nouveau-depart\t" in (env["state"] / "versions.log").read_text()
    # une version suivante avec la même configuration : refus du second départ, la mise à jour ordinaire passe
    commit(env["up"], "v4", {"version": "4"})
    r = run(env, "--appliquer", "--nouveau-depart")
    assert r.returncode == 1 and "déjà appliqué" in r.stdout and head(env) == v3
    r = run(env, "--appliquer")
    assert r.returncode == 0 and (env["tmp"] / "departs.log").read_text().count("depart") == 1


def test_maj_depart_refuse_par_le_script_retablit_l_ancienne_version(env):  # noqa: F811
    _avec_depart(env, code=2)
    avant = head(env)
    commit(env["up"], "v3", {"version": "3", "config/nouveau_depart.json": DEPART_JSON})
    r = run(env, "--appliquer", "--nouveau-depart")
    assert r.returncode == 1 and "REFUS : test" in r.stdout and head(env) == avant
    assert not (env["state"] / "nouveau_depart.json").exists()
    assert "\trefus-nouveau-depart\t" in (env["state"] / "versions.log").read_text()


def test_maj_depart_puis_version_cassee_restaure_les_donnees(env):  # noqa: F811
    _avec_depart(env)
    avant = head(env)
    commit(env["up"], "v3 cassée", {"version": "3", "CASSE": "1", "config/nouveau_depart.json": DEPART_JSON})
    r = run(env, "--appliquer", "--nouveau-depart")
    assert r.returncode == 1 and head(env) == avant
    assert (env["tmp"] / "restaurations.log").read_text().strip() == str(env["save"])   # données d'avant rétablies
    assert not (env["state"] / "nouveau_depart.json").exists()


def test_maj_depart_sans_configuration_refuse(env):  # noqa: F811
    _avec_depart(env)
    avant = head(env)
    commit(env["up"], "v3", {"version": "3"})
    r = run(env, "--appliquer", "--nouveau-depart")
    assert r.returncode == 1 and "config/nouveau_depart.json" in r.stdout and head(env) == avant
    assert not (env["tmp"] / "departs.log").exists()

"""PATCH 14.2 — Face ID (clés d'accès WebAuthn) et mises à jour : vérification INDÉPENDANTE par le moteur et par
l'agent de l'hôte ; rejeu, commit modifié, action modifiée, origine, RP ID, révocation, récupération, retour arrière ;
méthode de secours conservée ; aucun effet sur les portefeuilles ni l'apprentissage.

Tests AUTOMATISÉS (authentificateur logiciel au format Face ID). Aucun test n'est effectué ici sur un iPhone physique."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import time

import pytest
from cryptography.hazmat.primitives.asymmetric import ec

from backend.core import passkey as P
from backend.core.clock import FakeClock
from backend.core.command_sig import sign
from tests.conftest import post_command
from tests.passkey_outils import ORIGINE, RP, Authentificateur, autorisation
from tests.test_patch8_maj_iphone import agent, demander, etat, lancer  # noqa: F401 — fixture réutilisée
from tests.test_phase8_mise_a_jour import commit, env, head  # noqa: F401
from tests.test_resilience import CMD_KEY, make_engine, signed_payload

NOW = 1_770_000_000_000
NODE = shutil.which("node")


# ------------------------------------------------------------------ cryptographie
def test_es256_python_pur_identique_a_cryptography():
    from cryptography.hazmat.primitives import hashes
    for _ in range(5):
        au = Authentificateur()
        msg = os.urandom(50)
        sig = au.k.sign(msg, ec.ECDSA(hashes.SHA256()))
        assert P._verify_pur(au.raw, sig, msg) and P.verify_es256(au.raw, sig, msg)
        assert not P._verify_pur(au.raw, sig, msg + b"x") and not P.verify_es256(au.raw, sig, msg + b"x")
        mauvais = bytearray(au.raw)
        mauvais[40] ^= 1                                       # point hors de la courbe
        assert not P._verify_pur(bytes(mauvais), sig, msg) and not P.verify_es256(bytes(mauvais), sig, msg)
    with pytest.raises(ValueError):
        P._der_sig(b"\x30\x02\x02\x00")


# ------------------------------------------------------------------ vérification d'une autorisation (cœur commun)
def _v(reg, a, asr, **kw):
    base = {"cle_hmac": CMD_KEY, "rp_id": RP, "origine": ORIGINE, "now_ms": NOW + 1000, "nonces_utilises": set(),
            "actions": {"installer", "revenir"}}
    return P.verifier_assertion(reg, a, asr, **{**base, **kw})


def test_autorisation_valide_puis_tous_les_refus():
    au = Authentificateur()
    reg = [au.entree(CMD_KEY)]
    a = autorisation("installer", commit="a" * 40, ts=NOW)
    assert _v(reg, a, au.assertion(a))[0] is None
    cas = {
        "rejeu": (a, au.assertion(a), {"nonces_utilises": {a["nonce"]}}, "rejeu"),
        "commit modifié après autorisation": ({**a, "commit": "b" * 40}, au.assertion(a), {}, "défi signé"),
        "action modifiée": ({**a, "action": "revenir"}, au.assertion(a), {}, "défi signé"),
        "action interdite": (autorisation("supprimer", ts=NOW), None, {}, "non autorisée"),
        "expirée": (a, au.assertion(a), {"now_ms": NOW + 6 * 60_000}, "expirée"),
        "future": (a, au.assertion(a), {"now_ms": NOW - 60_000}, "futur"),
        "avant révocation": (a, au.assertion(a), {"not_before_ms": NOW}, "révocation"),
        "origine": (a, au.assertion(a, origine="https://pirate.test"), {}, "origine"),
        "rp id": (a, au.assertion(a, rp="pirate.test"), {}, "RP ID"),
        "sans Face ID": (a, au.assertion(a, flags=0x01), {}, "vérification de l'utilisateur"),
        "type": (a, au.assertion(a, typ="webauthn.create"), {}, "autre type"),
        "signature": (a, au.assertion(a, cle=ec.generate_private_key(ec.SECP256R1())), {}, "signature de la clé"),
        "domaine": ({**a, "rp_id": "autre.test"}, au.assertion({**a, "rp_id": "autre.test"}), {}, "autre domaine"),
        "révoquée": (a, au.assertion(a), {"revoquees": {au.id}}, "révoquée"),
        "phrase changée": (a, au.assertion(a), {"cle_hmac": bytes(32)}, "autre phrase"),
        "clé inconnue": (a, Authentificateur().assertion(a), {}, "inconnue"),
    }
    for nom, (aa, asr, kw, motif) in cas.items():
        why = _v(reg, aa, asr or au.assertion(aa), **kw)[0]
        assert why is not None and motif in why, (nom, why)
    # inscription falsifiée (clé substituée par l'API) : refusée
    e2 = {**reg[0], "cle_publique": P.b64u(Authentificateur().raw)}
    assert "incohérente" in _v([e2], a, au.assertion(a))[0]


def test_compteur_de_signatures_non_croissant_refuse():
    au = Authentificateur(compteur=True)
    e = au.entree(CMD_KEY)
    a = autorisation("installer", commit="a" * 40, ts=NOW)
    why, _, c = _v([e], a, au.assertion(a))
    assert why is None and c == 1
    e["sign_count"] = 5
    a2 = autorisation("installer", commit="a" * 40, ts=NOW, nonce="nonce-0002")
    assert "clonée" in _v([e], a2, au.assertion(a2))[0]


# ------------------------------------------------------------------ moteur
def _inscrire(eng, au, cid="pk1", nom="iPhone", key=CMD_KEY, password_ok=True, ts=None):
    ts = ts or eng.clock.now_ms()
    f = P.champs_inscription(au.id, P.b64u(au.raw), nom, RP)
    p = {"password_ok": password_ok, "credential_id": au.id, "cle_publique": P.b64u(au.raw), "nom": nom,
         "signature": sign(key, P.ENROLL, ts, f"n-{cid}", f), "sig_ts": ts, "sig_nonce": f"n-{cid}", "sig_fields": f}
    post_command(eng, cid, ts, "passkey_enroll", p)


def _res(db):
    return {r["id"]: json.loads(r["result"]) for r in db.q("SELECT id, result FROM control_commands WHERE result IS NOT NULL")}


async def test_moteur_inscription_essai_maj_rejeu_et_revocation(tmp_path, monkeypatch):
    monkeypatch.setenv("NELYQOR_DOMAIN", RP)
    clock = FakeClock(NOW)
    eng, db = make_engine(tmp_path, clock, command_key=CMD_KEY)
    au, intrus = Authentificateur(), Authentificateur()
    _inscrire(eng, au)
    _inscrire(eng, intrus, cid="pk2", key=bytes(32))                 # API compromise : pas la phrase du propriétaire
    _inscrire(eng, Authentificateur(), cid="pk3", password_ok=False)  # session seule : refusé
    await eng.process_commands()
    r = _res(db)
    assert r["pk1"]["ok"] and not r["pk2"]["ok"] and "signature" in r["pk2"]["reasons"][0]
    assert not r["pk3"]["ok"] and "mot de passe" in r["pk3"]["reasons"][0]
    assert [e["id"] for e in db.kv_get("passkeys")] == [au.id]
    portefeuilles_avant = db.kv_get("observateurs_etat")
    # essai de bout en bout (aucun effet)
    a0 = autorisation("verification", ts=clock.now_ms(), nonce="essai-0001")
    post_command(eng, "t1", clock.now_ms(), "passkey_test", {"passkey": {"autorisation": a0, "assertion": au.assertion(a0)}})
    # installation autorisée par Face ID
    sha = "a" * 40
    a = autorisation("installer", commit=sha, ts=clock.now_ms(), nonce="maj-00000001")
    post_command(eng, "u1", clock.now_ms() + 1, "update_request",
                 {"commit": sha, "passkey": {"autorisation": a, "assertion": au.assertion(a)}})
    await eng.process_commands()
    r = _res(db)
    assert r["t1"]["ok"] and r["u1"]["ok"], r
    d = db.kv_get("maj_demande")
    assert d["id"] == a["nonce"] and d["commit"] == sha and d["action"] == "installer" and d["passkey"]["autorisation"] == a
    # rejeu de la même autorisation, commit modifié, méthode de secours : refusés / acceptée
    db.kv_set("maj_demande", {})
    a3 = autorisation("installer", commit=sha, ts=clock.now_ms(), nonce="maj-00000003")
    post_command(eng, "u2", clock.now_ms() + 2, "update_request",
                 {"commit": sha, "passkey": {"autorisation": a, "assertion": au.assertion(a)}})
    post_command(eng, "u3", clock.now_ms() + 3, "update_request",
                 {"commit": "b" * 40, "passkey": {"autorisation": {**a3, "commit": "b" * 40}, "assertion": au.assertion(a3)}})
    await eng.process_commands()
    r = _res(db)
    assert not r["u2"]["ok"] and "rejeu" in r["u2"]["reasons"][0]
    assert not r["u3"]["ok"] and "défi signé" in r["u3"]["reasons"][0]
    p = signed_payload("update_request", {"commit": sha}, clock.now_ms(), "secours-1")
    post_command(eng, "u4", clock.now_ms() + 4, "update_request", {**p, "commit": sha})
    await eng.process_commands()
    assert _res(db)["u4"]["ok"]                                      # ancienne méthode conservée en secours
    # Face ID ne remplace PAS la signature des commandes du mode réel
    a5 = autorisation("installer", commit=sha, ts=clock.now_ms(), nonce="reel-0000001")
    post_command(eng, "r1", clock.now_ms() + 5, "activate_real",
                 {"password_ok": True, "confirmation": "x", "passkey": {"autorisation": a5, "assertion": au.assertion(a5)}})
    # révocation par Face ID, puis la clé ne peut plus rien autoriser
    a6 = autorisation("revoquer_cle", cible=au.id, ts=clock.now_ms(), nonce="rev-00000001")
    post_command(eng, "v1", clock.now_ms() + 6, "passkey_revoke",
                 {"cible": au.id, "passkey": {"autorisation": a6, "assertion": au.assertion(a6)}})
    await eng.process_commands()
    db.kv_set("maj_demande", {})
    a7 = autorisation("installer", commit=sha, ts=clock.now_ms(), nonce="maj-00000007")
    post_command(eng, "u7", clock.now_ms() + 7, "update_request",
                 {"commit": sha, "passkey": {"autorisation": a7, "assertion": au.assertion(a7)}})
    await eng.process_commands()
    r = _res(db)
    assert not r["r1"]["ok"] and eng.guardian.state.name == "SIMULATION"
    assert r["v1"]["ok"] and db.kv_get("passkeys")[0]["revoquee_ms"]
    assert not r["u7"]["ok"] and "révoquée" in r["u7"]["reasons"][0]
    assert db.kv_get("observateurs_etat") == portefeuilles_avant      # portefeuilles et apprentissage intacts


async def test_moteur_essai_de_la_phrase_de_signature(tmp_path):
    clock = FakeClock(NOW)
    eng, db = make_engine(tmp_path, clock, command_key=CMD_KEY)
    post_command(eng, "s1", NOW, "signature_test", signed_payload("signature_test", {"test": "phrase"}, NOW, "st-1"))
    bad = signed_payload("signature_test", {"test": "phrase"}, NOW, "st-2")
    post_command(eng, "s2", NOW + 1, "signature_test", {**bad, "signature": sign(bytes(32), "signature_test", NOW, "st-2", {"test": "phrase"})})
    await eng.process_commands()
    r = _res(db)
    assert r["s1"]["ok"] and "correcte" in r["s1"]["note"]
    assert not r["s2"]["ok"] and "phrase de signature saisie ne correspond pas" in r["s2"]["reasons"][0]


# ------------------------------------------------------------------ agent de l'hôte (vérification indépendante)
def _registre(a, *entrees):
    f = a["tmp"] / "passkeys.json"
    f.write_text(json.dumps(list(entrees)))
    a["e"].update(NELYQOR_DOMAIN=RP, NELYQOR_MAJ_LIRE_PASSKEYS=f"cat {f}")
    return f


def _demander_fid(a, au, sha, action="installer", nonce=None, signe=None, ts=None):
    nonce = nonce or f"fid-{time.time_ns()}"
    au_ = autorisation(action, commit=signe or sha, ts=ts or int(time.time() * 1000), nonce=nonce)
    a["dem"].write_text(json.dumps({"id": nonce, "commit": sha, "ts": int(time.time() * 1000), "action": action,
                                    "passkey": {"autorisation": au_, "assertion": au.assertion(au_)}}))
    return nonce


def test_agent_installation_et_retour_arriere_par_face_id(agent):  # noqa: F811
    au = Authentificateur()
    _registre(agent, au.entree(CMD_KEY))
    v2 = commit(agent["up"], "v2", {"version": "2"})
    agent["gh"].runs[v2] = {"nelyqor-trading": "success"}
    n = _demander_fid(agent, au, v2)
    r = lancer(agent)
    assert r.returncode == 0, r.stdout + r.stderr
    assert head(agent) == v2 and etat(agent)["derniere"]["resultat"] == "reussie" and etat(agent)["derniere"]["id"] == n
    lancer(agent)                                                    # même demande : jamais réinstallée
    assert agent["tmp"].joinpath("docker.log").read_text().count("compose up") == 1
    # retour arrière autorisé par Face ID : action « revenir » exigée
    _demander_fid(agent, au, agent["v1"], action="installer")
    assert lancer(agent).returncode == 2 and "ne correspond pas" in etat(agent)["derniere"]["raison"]
    _demander_fid(agent, au, agent["v1"], action="revenir")
    r = lancer(agent)
    assert r.returncode == 0, r.stdout + r.stderr
    assert head(agent) == agent["v1"] and etat(agent)["derniere"]["resultat"] == "reussie"


@pytest.mark.parametrize("cas", ["phrase_changee", "revoquee_moteur", "revoquee_hote", "commit_modifie", "rejeu",
                                 "sans_registre", "origine", "expiree", "non_signee"])
def test_agent_refuse_sans_rien_installer(agent, cas):  # noqa: F811
    au = Authentificateur()
    e = au.entree(bytes(32) if cas == "phrase_changee" else CMD_KEY)
    if cas == "revoquee_moteur":
        e["revoquee_ms"] = 1
    _registre(agent, *([] if cas == "sans_registre" else [e]))
    v2 = commit(agent["up"], "v2", {"version": "2"})
    agent["gh"].runs[v2] = {"nelyqor-trading": "success"}
    if cas == "revoquee_hote":
        agent["dir"].mkdir(parents=True, exist_ok=True)
        (agent["dir"] / "passkeys_revoquees.json").write_text(json.dumps([au.id]))
    if cas == "origine":
        agent["e"]["NELYQOR_PASSKEY_ORIGIN"] = "https://autre.test"
    if cas == "rejeu":
        agent["dir"].mkdir(parents=True, exist_ok=True)
        (agent["dir"] / "demandes_traitees.json").write_text(json.dumps(["deja-vu"]))
        au_ = autorisation("installer", commit=v2, ts=int(time.time() * 1000), nonce="deja-vu")
        agent["dem"].write_text(json.dumps({"id": "autre-id", "commit": v2, "passkey": {"autorisation": au_,
                                                                                      "assertion": au.assertion(au_)}}))
    elif cas == "non_signee":
        agent["dem"].write_text(json.dumps({"id": "x-1", "commit": v2}))
    else:
        _demander_fid(agent, au, v2, signe=agent["v1"] if cas == "commit_modifie" else None,
                      ts=int(time.time() * 1000) - 10 * 60_000 if cas == "expiree" else None)
    r = lancer(agent)
    assert r.returncode == 2, (cas, r.stdout + r.stderr)
    assert head(agent) == agent["v1"] and etat(agent)["derniere"]["resultat"] == "refusee"
    log = agent["tmp"] / "docker.log"
    assert not log.exists() or "compose up" not in log.read_text()


def test_agent_methode_de_secours_inchangee(agent):  # noqa: F811
    v2 = commit(agent["up"], "v2", {"version": "2"})
    agent["gh"].runs[v2] = {"nelyqor-trading": "success"}
    demander(agent, v2)
    assert lancer(agent).returncode == 0 and head(agent) == v2


def test_recuperation_serveur_revocation_moteur_et_hote(tmp_path):
    import sqlite3
    db = tmp_path / "e.db"
    cx = sqlite3.connect(db)
    cx.execute("CREATE TABLE kv (k TEXT PRIMARY KEY, v TEXT NOT NULL, updated_ms INTEGER)")
    au = Authentificateur()
    cx.execute("INSERT INTO kv VALUES('passkeys', ?, 0)", (json.dumps([au.entree(CMD_KEY)]),))
    cx.commit()
    cx.close()
    envir = {**os.environ, "NELYQOR_DB_PATH": str(db), "NELYQOR_MAJ_DIR": str(tmp_path / "maj")}
    run = lambda *a: subprocess.run(["python3", "scripts/passkeys_admin.py", *a], env=envir, capture_output=True, text=True,  # noqa: E731
                                    cwd=P.__file__.rsplit("/backend/", 1)[0], timeout=60)
    assert au.id in run("lister").stdout
    assert "1 clé(s) révoquée(s)" in run("revoquer", "tout").stdout
    reg = json.loads(sqlite3.connect(db).execute("SELECT v FROM kv WHERE k='passkeys'").fetchone()[0])
    assert reg[0]["revoquee_ms"]
    assert run("revoquer-hote", au.id).returncode == 0
    assert au.id in json.loads((tmp_path / "maj" / "passkeys_revoquees.json").read_text())


# ------------------------------------------------------------------ iPhone (JavaScript) : même défi, même clé
@pytest.mark.skipif(NODE is None, reason="node absent")
def test_javascript_extrait_la_cle_et_calcule_le_meme_defi(tmp_path):
    au = Authentificateur()
    ins = au.inscription(b"\x01" * 32)
    a = autorisation("installer", commit="a" * 40, ts=NOW, nonce="éé-unicode-1")
    root = P.__file__.rsplit("/backend/", 1)[0]
    fe = tmp_path / "fe"            # copie sans les suffixes de version (?v=) résolus en production par le serveur
    shutil.copytree(f"{root}/frontend", fe)
    for f in fe.glob("*.js"):
        f.write_text(re.sub(r'\.js\?v=[0-9-]+"', '.js"', f.read_text()))
    code = f"""import {{ clePublique, unb64u, b64u }} from "{fe}/passkey.js";
import {{ canonical }} from "{fe}/sig.js";
const k = clePublique(unb64u({json.dumps(ins["response"]["attestationObject"])}).buffer);
const d = new Uint8Array(await crypto.subtle.digest("SHA-256", new TextEncoder().encode(canonical({json.dumps(a, ensure_ascii=False)}))));
console.log(JSON.stringify({{ id: k.credentialId, cle: k.cle, defi: b64u(d) }}));"""
    (tmp_path / "t.mjs").write_text(code)
    r = subprocess.run([NODE, str(tmp_path / "t.mjs")], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    o = json.loads(r.stdout)
    assert o == {"id": au.id, "cle": P.b64u(au.raw), "defi": P.b64u(P.defi(a))}


# ------------------------------------------------------------------ API (py_webauthn) — exécutés en recette GitHub
def _client(tmp_path, monkeypatch):
    pytest.importorskip("webauthn")
    from fastapi.testclient import TestClient

    from backend.api.app import create_app
    from backend.api.auth import AuthManager, hash_password
    from backend.core.config import Settings
    from backend.storage.channels import open_command_writer
    monkeypatch.setenv("NELYQOR_DOMAIN", RP)
    s = Settings(db_path=tmp_path / "e.db", role="api", secrets_dir=tmp_path, cookie_secure=True)
    open_command_writer(s.commands_file).close()
    pw = "un-mot-de-passe-solide-42"
    am = AuthManager(hash_password(pw))
    c = TestClient(create_app(s, am), base_url=ORIGINE)
    csrf = c.post("/api/login", json={"password": pw}).json()["csrf"]
    return c, {"X-CSRF-Token": csrf}, pw, s, am


def _commandes(s):
    import sqlite3
    return [(r[0], json.loads(r[1])) for r in sqlite3.connect(s.commands_file).execute(
        "SELECT command, payload FROM control_commands ORDER BY ts")]


def test_api_inscription_defi_unique_et_relais(tmp_path, monkeypatch):
    c, h, pw, s, _ = _client(tmp_path, monkeypatch)
    assert c.get("/api/passkeys").json()["rp_id"] == RP
    assert c.post("/api/passkeys/options_inscription", json={"password": pw}).status_code == 403          # CSRF
    r = c.post("/api/passkeys/options_inscription", json={"password": "faux"}, headers=h)
    assert r.status_code == 403 and "mot de passe ou code incorrect" in r.json()["error"]
    o = c.post("/api/passkeys/options_inscription", json={"password": pw}, headers=h).json()
    assert o["options"]["authenticatorSelection"]["userVerification"] == "required"
    au = Authentificateur()
    cred = au.inscription(P.unb64u(o["options"]["challenge"]))
    f = P.champs_inscription(au.id, P.b64u(au.raw), "iPhone", RP)
    body = {"jeton": o["jeton"], "credential": cred, "nom": "iPhone", "cle_publique": P.b64u(au.raw),
            "signature": "s", "sig_ts": 1, "sig_nonce": "n", "sig_fields": f}
    autre = {**body, "cle_publique": P.b64u(Authentificateur().raw)}
    assert c.post("/api/passkeys/inscrire", json=autre, headers=h).status_code == 403    # clé substituée
    o = c.post("/api/passkeys/options_inscription", json={"password": pw}, headers=h).json()
    body.update(jeton=o["jeton"], credential=au.inscription(P.unb64u(o["options"]["challenge"])))
    assert c.post("/api/passkeys/inscrire", json=body, headers=h).status_code == 200
    assert c.post("/api/passkeys/inscrire", json=body, headers=h).status_code == 403     # jeton à usage unique
    assert _commandes(s)[-1][0] == "passkey_enroll" and _commandes(s)[-1][1]["password_ok"] is True
    # le moteur a inscrit la clé : la copie d'affichage la publie (simulée ici)
    from backend.storage.db import Database
    Database(s.display_file).kv_set("passkeys", [au.entree(CMD_KEY)])
    d = c.get("/api/passkeys/defi").json()
    assert d["cles"] == [au.id]
    a = {**autorisation("installer", defi_api=d["defi"], commit="c" * 40), "ts": int(time.time() * 1000)}
    ok = {"commit": "c" * 40, "autorisation": a, "assertion": au.assertion(a)}
    assert c.post("/api/control/mise_a_jour_faceid", json=ok, headers=h).status_code == 200
    r = c.post("/api/control/mise_a_jour_faceid", json=ok, headers=h)                    # défi déjà consommé
    assert r.status_code == 403 and "déjà utilisé" in r.json()["error"]
    d = c.get("/api/passkeys/defi").json()
    a = {**autorisation("installer", defi_api=d["defi"], commit="c" * 40), "ts": int(time.time() * 1000)}
    r = c.post("/api/control/mise_a_jour_faceid", headers=h,
               json={"commit": "c" * 40, "autorisation": a, "assertion": au.assertion(a, origine="https://pirate.test")})
    assert r.status_code == 403
    assert c.post("/api/control/mise_a_jour_faceid", headers=h, json={**ok, "commit": "d" * 40}).status_code == 422
    cmds = [x for x in _commandes(s) if x[0] == "update_request"]
    assert len(cmds) == 1 and cmds[0][1]["passkey"]["autorisation"]["commit"] == "c" * 40


def test_api_messages_precis_de_reauthentification(tmp_path, monkeypatch):
    c, h, pw, s, am = _client(tmp_path, monkeypatch)
    from backend.api import totp
    am._save_2fa(secret=totp.new_secret(), enabled=1)
    body = {"commit": "c" * 40, "password": pw, "signature": "x", "sig_ts": 1, "sig_nonce": "n", "sig_fields": {}}
    r = c.post("/api/control/mise_a_jour", json=body, headers=h)
    assert r.status_code == 403 and "code à 6 chiffres requis" in r.json()["error"]
    sec = am._2fa()["secret"]
    code = totp.code_at(sec, int(time.time() // totp.STEP_S))
    assert c.post("/api/control/mise_a_jour", json={**body, "code": code}, headers=h).status_code == 200
    r = c.post("/api/control/mise_a_jour", json={**body, "code": code}, headers=h)
    assert r.status_code == 403 and "déjà servi" in r.json()["error"]
    r = c.post("/api/control/mise_a_jour", json={**body, "password": "faux", "code": code}, headers=h)
    assert "mot de passe ou code incorrect" in r.json()["error"] and "déjà servi" not in r.json()["error"]
    r = c.post("/api/control/mise_a_jour", json={**body, "commit": "zz"}, headers=h)
    assert r.status_code == 422 and "commit" in r.json()["error"] and pw not in r.text


def test_aucun_secret_journalise_et_interface():
    root = P.__file__.rsplit("/backend/", 1)[0]
    js = open(f"{root}/frontend/app.js").read()
    assert "Confirmer avec Face ID" in js and "Sécurité et Face ID" in js and "méthode de secours" in js
    assert 'action: retour ? "revenir" : "installer", commit' in js and "suivreMaj(" in js
    pk = open(f"{root}/frontend/passkey.js").read()
    assert 'userVerification: "required"' in pk and "localStorage" not in pk
    api = open(f"{root}/backend/api/app.py").read()
    assert "log.info(body.password" not in api and "audit(" in api
    core = open(f"{root}/backend/core/passkey.py").read() + open(f"{root}/scripts/maj_agent.py").read()
    assert "print(key" not in core and "import logging" not in open(f"{root}/backend/core/passkey.py").read()

"""Phase 8 — compte propriétaire : identifiant + mot de passe, double authentification (TOTP RFC 6238, anti-rejeu),
codes de récupération à usage unique, sessions par appareil persistantes (redémarrage de l'API), liste et révocation."""
from __future__ import annotations

import time

import pytest
from fastapi.testclient import TestClient

from backend.api import totp
from backend.api.app import create_app
from backend.api.auth import AuthManager, device_label, hash_password
from backend.core.config import Settings
from backend.storage.channels import open_api_db

PW = "un-mot-de-passe-solide-42"
UA_IPHONE = "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 Version/18.0 Safari/604.1"
UA_MAC = "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_0) AppleWebKit/605.1.15 Version/18.0 Safari/605.1.15"


# ------------------------------------------------------------------ TOTP
def test_totp_rfc6238_vectors():
    # RFC 6238, annexe B (SHA-1, clé ASCII "12345678901234567890"), 8 chiffres tronqués à 6 (mêmes 6 derniers)
    import base64
    sec = base64.b32encode(b"12345678901234567890").decode()
    for t, expected8 in ((59, "94287082"), (1111111109, "07081804"), (1234567890, "89005924"),
                         (2000000000, "69279037")):
        assert totp.code_at(sec, t // 30) == expected8[-6:]


def test_totp_window_and_replay():
    sec = totp.new_secret()
    now = 1_800_000_000.0
    step = int(now // 30)
    assert totp.verify(sec, totp.code_at(sec, step), now=now) == step
    assert totp.verify(sec, totp.code_at(sec, step - 1), now=now) == step - 1  # horloge du téléphone en retard
    assert totp.verify(sec, totp.code_at(sec, step - 3), now=now) is None
    assert totp.verify(sec, totp.code_at(sec, step), now=now, last_step=step) is None  # rejeu refusé
    assert totp.verify(sec, "12345", now=now) is None
    assert totp.provisioning_uri(sec, "alice").startswith("otpauth://totp/Nelyqor:alice?secret=")


def test_recovery_codes_hashed_and_single_use():
    codes = totp.new_recovery_codes()
    assert len(codes) == 10 and len(set(codes)) == 10 and all(len(c) == 10 for c in codes)
    hashes = [totp.hash_recovery(c) for c in codes]
    assert not any(c in h for c, h in zip(codes, hashes, strict=True))  # jamais en clair
    assert totp.match_recovery(codes[3].lower(), hashes) == hashes[3]  # casse et espaces indifférents
    assert totp.match_recovery("AAAAAAAAAA", hashes) is None


# ------------------------------------------------------------------ gestionnaire
def mgr(tmp_path, **kw):
    return AuthManager(hash_password(PW), store=open_api_db(tmp_path / "api.db"), **kw)


def enable_2fa(a: AuthManager) -> tuple[str, list[str]]:
    sec = a.begin_2fa()["secret"]
    codes = a.confirm_2fa(totp.code_at(sec, int(time.time() // 30)))
    assert codes
    return sec, codes


def test_username_checked_when_configured(tmp_path):
    a = mgr(tmp_path, username="Proprietaire")
    assert a.login(PW, "1.1.1.1", username="autre") is None
    assert a.login(PW, "1.1.1.2", username="proprietaire") is not None  # casse indifférente
    assert mgr(tmp_path / "b").login(PW, "1.1.1.3") is not None  # non configuré : compatibilité


def test_2fa_login_requires_code_and_rejects_replay(tmp_path):
    a = mgr(tmp_path)
    sec, _ = enable_2fa(a)
    assert a.login(PW, "1.1.1.1") is None  # sans code
    assert a.login(PW, "1.1.1.1", code="000000") is None
    # le pas courant a servi à l'activation : le code suivant (pas +1, tolérance) est accepté, une seule fois
    nxt = totp.code_at(sec, int(time.time() // 30) + 1)
    assert a.login(PW, "1.1.1.2", code=nxt) is not None
    assert a.login(PW, "1.1.1.3", code=nxt) is None  # rejeu
    assert a.login("mauvais-mot-de-passe!", "1.1.1.4", code=totp.code_at(sec, int(time.time() // 30) + 1)) is None


def test_recovery_code_single_use_and_regeneration(tmp_path):
    a = mgr(tmp_path)
    _, codes = enable_2fa(a)
    assert a.login(PW, "2.2.2.2", code=codes[0]) is not None
    assert a.login(PW, "2.2.2.3", code=codes[0]) is None  # déjà utilisé
    assert a.twofa_status()["codes_recuperation_restants"] == 9
    fresh = a.new_recovery_codes()
    assert a.login(PW, "2.2.2.4", code=codes[1]) is None  # anciens codes invalidés
    assert a.login(PW, "2.2.2.5", code=fresh[0]) is not None


def test_2fa_pending_expires_and_wrong_code(tmp_path):
    a = mgr(tmp_path)
    sec = a.begin_2fa()["secret"]
    assert a.confirm_2fa("000000") is None
    a.store.exec("UPDATE owner_2fa SET pending_ts=?", (int(time.time()) - 3600,))
    assert a.confirm_2fa(totp.code_at(sec, int(time.time() // 30))) is None
    assert not a.twofa_enabled()


def test_reauth_requires_second_factor(tmp_path):
    a = mgr(tmp_path)
    sec, codes = enable_2fa(a)
    assert not a.verify_reauth(PW, "3.3.3.3")
    assert a.verify_reauth(PW, "3.3.3.4", code=codes[5])


def test_sessions_survive_restart_and_are_bound_to_password(tmp_path):
    a = mgr(tmp_path)
    s = a.login(PW, "4.4.4.4", device="iPhone · Safari")
    assert s
    b = mgr(tmp_path)  # « redémarrage » de l'API : nouvelle instance, même api.db
    b.password_hash = a.password_hash
    got = b.get(s.sid)
    assert got and got.csrf == s.csrf and got.device == "iPhone · Safari"
    b.password_hash = hash_password("un-autre-mot-de-passe-77")  # nouveau mot de passe : sessions fermées
    assert b.get(s.sid) is None


def test_session_id_never_stored_in_clear(tmp_path):
    a = mgr(tmp_path)
    s = a.login(PW, "5.5.5.5")
    assert s
    raw = (tmp_path / "api.db").read_bytes()
    assert s.sid.encode() not in raw


def test_devices_list_revoke_and_expiry(tmp_path):
    a = mgr(tmp_path)
    s1 = a.login(PW, "6.6.6.1", device="iPhone · Safari")
    s2 = a.login(PW, "6.6.6.2", device="Mac · Safari")
    s3 = a.login(PW, "6.6.6.3", device="iPad · Safari")
    assert s1 and s2 and s3
    devs = a.devices(s1.sid)
    assert len(devs) == 3 and sum(d["actuelle"] for d in devs) == 1
    other = next(d for d in devs if d["appareil"].startswith("Mac"))
    assert a.revoke(other["id"])
    assert a.get(s2.sid) is None and a.get(s1.sid) is not None
    assert a.revoke_others(s1.sid) == 1
    assert a.get(s3.sid) is None and a.get(s1.sid) is not None
    assert not a.revoke("pas-un-id")
    a.store.exec("UPDATE owner_sessions SET last_seen=?", (int(time.time()) - a.idle_s - 5,))
    assert a.get(s1.sid) is None and a.devices() == []


def test_enabling_2fa_closes_other_sessions(tmp_path):
    a = mgr(tmp_path)
    s1, s2 = a.login(PW, "7.7.7.1"), a.login(PW, "7.7.7.2")
    assert s1 and s2
    sec = a.begin_2fa()["secret"]
    assert a.confirm_2fa(totp.code_at(sec, int(time.time() // 30)), keep_sid=s1.sid)
    assert a.get(s1.sid) is not None and a.get(s2.sid) is None


def test_device_label():
    assert device_label(UA_IPHONE) == "iPhone · Safari"
    assert device_label(UA_MAC) == "Mac · Safari"
    assert device_label("") == "Appareil · navigateur"


# ------------------------------------------------------------------ API de bout en bout
@pytest.fixture
def client(tmp_path):
    s = Settings(db_path=tmp_path / "engine.db", role="api", secrets_dir=tmp_path, cookie_secure=True)
    app = create_app(s, AuthManager(hash_password(PW), username="proprio"))
    c = TestClient(app, base_url="https://testserver", headers={"user-agent": UA_IPHONE})
    c.app_ = app  # type: ignore[attr-defined]
    return c


def _login(c, code=""):
    r = c.post("/api/login", json={"username": "proprio", "password": PW, "code": code})
    return r


def test_api_2fa_full_flow(client):
    r = _login(client)
    assert r.status_code == 200
    h = {"X-CSRF-Token": r.json()["csrf"]}
    st = client.get("/api/compte").json()
    assert st["active"] is False and st["identifiant_configure"] and st["appareils"][0]["appareil"] == "iPhone · Safari"
    assert client.post("/api/compte/2fa/debut", json={"password": "faux-mot-de-passe-123"}, headers=h).status_code == 403
    b = client.post("/api/compte/2fa/debut", json={"password": PW}, headers=h).json()
    assert b["uri"].startswith("otpauth://totp/") and b["secret"]
    assert client.post("/api/compte/2fa/confirmer", json={"code": "000000"}, headers=h).status_code == 400
    code = totp.code_at(b["secret"], int(time.time() // 30))
    r = client.post("/api/compte/2fa/confirmer", json={"code": code}, headers=h)
    assert r.status_code == 200 and len(r.json()["codes_recuperation"]) == 10
    rec = r.json()["codes_recuperation"]
    assert client.get("/api/compte").json()["active"] is True  # la session courante reste ouverte
    # connexion depuis un autre appareil : le code est exigé, même message qu'un mauvais mot de passe
    other = TestClient(client.app_, base_url="https://testserver", headers={"user-agent": UA_MAC})
    bad = _login(other)
    assert bad.status_code == 401 and bad.json()["error"] == "identifiants invalides"
    ok = _login(other, code=rec[0])
    assert ok.status_code == 200
    devs = client.get("/api/compte").json()["appareils"]
    assert {d["appareil"] for d in devs} == {"iPhone · Safari", "Mac · Safari"}
    mac = next(d for d in devs if d["appareil"] == "Mac · Safari")
    assert client.post("/api/compte/appareils/revoquer", json={"id": mac["id"]}, headers=h).json()["ok"]
    assert other.get("/api/status").status_code == 401  # appareil révoqué
    assert client.get("/api/status").status_code == 200
    audit = [r["action"] for r in client.app_.state.api_db.q("SELECT action FROM audit")]
    assert "2fa activee" in audit and "appareil revoque" in audit
    # désactivation : mot de passe + second facteur
    assert client.post("/api/compte/2fa/desactiver", json={"password": PW}, headers=h).status_code == 403
    assert client.post("/api/compte/2fa/desactiver", json={"password": PW, "code": rec[1]}, headers=h).status_code == 200
    assert client.get("/api/compte").json()["active"] is False


def test_api_csrf_required_for_account_changes(client):
    _login(client)
    assert client.post("/api/compte/2fa/debut", json={"password": PW}).status_code == 403
    assert client.post("/api/compte/appareils/revoquer_autres").status_code == 403


def test_api_wrong_username_refused(client):
    r = client.post("/api/login", json={"username": "intrus", "password": PW})
    assert r.status_code == 401


def test_api_session_survives_api_restart(tmp_path):
    s = Settings(db_path=tmp_path / "engine.db", role="api", secrets_dir=tmp_path, cookie_secure=True)
    h = hash_password(PW)
    c1 = TestClient(create_app(s, AuthManager(h)), base_url="https://testserver")
    assert c1.post("/api/login", json={"password": PW}).status_code == 200
    cookie = c1.cookies.get("nq_session")
    c2 = TestClient(create_app(s, AuthManager(h)), base_url="https://testserver")  # API redémarrée
    c2.cookies.set("nq_session", cookie)
    assert c2.get("/api/status").status_code == 200


def test_owner_secret_parsing_backward_compatible():
    from backend.api.auth import parse_owner_secret, valid_username
    h = hash_password(PW)
    assert parse_owner_secret(h + "\n") == (h, None)  # installations existantes : une seule ligne
    assert parse_owner_secret(f"{h}\nidentifiant=proprio\n") == (h, "proprio")
    assert parse_owner_secret(None) == (None, None)
    assert valid_username("proprio.42") and not valid_username("a b") and not valid_username("ab")


def test_app_reads_username_from_secret(tmp_path):
    (tmp_path / "owner_password_hash").write_text(f"{hash_password(PW)}\nidentifiant=proprio\n")
    s = Settings(db_path=tmp_path / "engine.db", role="api", secrets_dir=tmp_path, cookie_secure=True)
    c = TestClient(create_app(s), base_url="https://testserver")
    assert c.post("/api/login", json={"password": PW}).status_code == 401
    assert c.post("/api/login", json={"username": "proprio", "password": PW}).status_code == 200


def _run_set_password(monkeypatch, dest, answers, flag=None, typed_user=None):
    import getpass
    import runpy
    import sys
    it = iter(answers)
    monkeypatch.setattr(getpass, "getpass", lambda *_: next(it))
    monkeypatch.setattr(sys.stdin, "isatty", lambda: typed_user is not None, raising=False)
    monkeypatch.setattr("builtins.input", lambda *_: typed_user or "")
    monkeypatch.setattr(sys, "argv", ["set_password.py", str(dest)] + ([flag] if flag else []))
    runpy.run_path("scripts/set_password.py", run_name="__main__")


def test_set_password_username_and_R6(tmp_path, monkeypatch):
    from backend.api.auth import parse_owner_secret, verify_password
    dest = tmp_path / "owner_password_hash"
    _run_set_password(monkeypatch, dest, [PW, PW, "phrase-de-signature-longue", "phrase-de-signature-longue"],
                      typed_user="proprio")
    h, u = parse_owner_secret(dest.read_text())
    assert u == "proprio" and h and verify_password(PW, h)
    # R6 : en --phrase-seule, une phrase identique au mot de passe EN VIGUEUR est refusée
    key = (tmp_path / "owner_command_key").read_text()
    with pytest.raises(SystemExit):
        _run_set_password(monkeypatch, dest, [PW, PW], "--phrase-seule")
    assert (tmp_path / "owner_command_key").read_text() == key
    # R6 : --les-deux atomique : phrase refusée => le mot de passe n'est PAS changé
    before = dest.read_text()
    with pytest.raises(SystemExit):
        _run_set_password(monkeypatch, dest, ["nouveau-mot-de-passe-99", "nouveau-mot-de-passe-99", "courte"])
    assert dest.read_text() == before
    # --mot-de-passe-seul sans terminal : l'identifiant est conservé
    _run_set_password(monkeypatch, dest, ["nouveau-mot-de-passe-99", "nouveau-mot-de-passe-99"], "--mot-de-passe-seul")
    h2, u2 = parse_owner_secret(dest.read_text())
    assert u2 == "proprio" and verify_password("nouveau-mot-de-passe-99", h2 or "")
    with pytest.raises(SystemExit):
        _run_set_password(monkeypatch, dest, [PW, PW], "--mot-de-passe-seul", typed_user="a b")


def test_compte_admin_closes_sessions_and_resets_2fa(tmp_path, capsys):
    import runpy
    mod = runpy.run_path("scripts/compte_admin.py")
    (tmp_path / "owner_password_hash").write_text(hash_password(PW) + "\n")
    s = Settings(db_path=tmp_path / "engine.db", role="api", secrets_dir=tmp_path, cookie_secure=True)
    h = (tmp_path / "owner_password_hash").read_text().strip()
    a = AuthManager(h, store=open_api_db(s.api_file))
    sec, _ = enable_2fa(a)
    sess = a.login(PW, "9.9.9.9", code=a.new_recovery_codes()[0])
    assert sess and a.get(sess.sid)
    assert mod["main"](["--fermer-sessions"], s) == 0
    assert a.get(sess.sid) is None and a.twofa_enabled()
    assert mod["main"](["--reinitialiser-2fa"], s) == 0
    assert not a.twofa_enabled() and a.login(PW, "9.9.9.8") is not None
    assert mod["main"](["--inconnu"], s) == 2
    assert sec not in capsys.readouterr().out  # le secret TOTP n'est jamais affiché
    rv = open("scripts/revoquer_acces.sh").read()
    assert "compte_admin.py --fermer-sessions" in rv and "--reinitialiser-2fa" in rv


# ------------------------------------------------------------------ contre-expertise (corrections)
def test_concurrent_replay_of_same_code_accepted_once(tmp_path):
    import threading
    a = mgr(tmp_path)
    sec, codes = enable_2fa(a)
    nxt = totp.code_at(sec, int(time.time() // 30) + 1)
    for code in (nxt, codes[0]):
        results: list[bool] = []
        barrier = threading.Barrier(8)

        def go(c=code):
            barrier.wait()
            results.append(a._check_second_factor(c, time.time()))
        ts = [threading.Thread(target=go) for _ in range(8)]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
        assert results.count(True) == 1, (code, results)


def test_concurrent_replay_across_two_api_processes(tmp_path):
    # deux gestionnaires (deux processus) sur la même base : la mise à jour conditionnelle refuse le second
    a = mgr(tmp_path)
    sec, codes = enable_2fa(a)
    b = AuthManager(a.password_hash, store=open_api_db(tmp_path / "api.db"))
    nxt = totp.code_at(sec, int(time.time() // 30) + 1)
    st_b = b._2fa()  # b a lu l'état AVANT que a ne consomme
    assert a._check_second_factor(nxt, time.time())
    assert not b._consume(st_b, nxt, time.time())
    st_b = b._2fa()
    assert a._check_second_factor(codes[2], time.time())
    assert not b._consume({**st_b, "recovery": a._2fa()["recovery"]}, codes[2], time.time())


def test_second_factor_bruteforce_blocked_then_unblocked(tmp_path):
    from backend.api.auth import MAX_2FA_FAILS_24H
    a = mgr(tmp_path, max_attempts_ip=10_000)
    sec, codes = enable_2fa(a)
    for i in range(MAX_2FA_FAILS_24H):
        assert a.login(PW, f"10.0.{i}.1", code="000000") is None  # IP différentes : le verrou par IP ne suffit pas
    st = a.twofa_status()
    assert st["second_facteur_bloque"] and st["echecs_second_facteur_24h"] == MAX_2FA_FAILS_24H
    assert a.login(PW, "10.9.9.9", code=codes[0]) is None  # même un bon code est refusé pendant le blocage
    assert a.twofa_status()["codes_recuperation_restants"] == 10  # et il n'est PAS consommé
    a.unblock_2fa()
    assert a.login(PW, "10.9.9.8", code=codes[0]) is not None
    # un mot de passe FAUX ne compte pas comme échec du second facteur (pas de blocage par un inconnu)
    for i in range(20):
        a.login("mauvais-mot-de-passe-x", f"10.1.{i}.1", code="000000")
    assert a.twofa_status()["echecs_second_facteur_24h"] == 0


def test_confirm_attempts_limited(tmp_path):
    from backend.api.auth import MAX_CONFIRM_FAILS
    a = mgr(tmp_path)
    sec = a.begin_2fa()["secret"]
    for _ in range(MAX_CONFIRM_FAILS):
        assert a.confirm_2fa("000000") is None
    assert a.confirm_2fa(totp.code_at(sec, int(time.time() // 30))) is None  # secret en attente abandonné
    assert not a.twofa_enabled()


def test_api_db_upgrade_from_previous_schema(tmp_path):
    from backend.storage.channels import API_MIGRATIONS
    from backend.storage.db import Database
    old = Database(tmp_path / "api.db", migrations=API_MIGRATIONS[:2])  # base créée par la version précédente
    old.exec("INSERT INTO owner_2fa(id,enabled,recovery) VALUES(1,0,'[]')")
    old.close()
    a = AuthManager(hash_password(PW), store=open_api_db(tmp_path / "api.db"))
    assert a.twofa_status()["echecs_second_facteur_24h"] == 0
    enable_2fa(a)
    assert a.twofa_enabled()


def test_compte_admin_unblock(tmp_path):
    import runpy
    mod = runpy.run_path("scripts/compte_admin.py")
    (tmp_path / "owner_password_hash").write_text(hash_password(PW) + "\n")
    s = Settings(db_path=tmp_path / "engine.db", role="api", secrets_dir=tmp_path, cookie_secure=True)
    a = AuthManager((tmp_path / "owner_password_hash").read_text().strip(), store=open_api_db(s.api_file),
                    max_attempts_ip=10_000)
    enable_2fa(a)
    for i in range(10):
        a.login(PW, f"1.2.3.{i}", code="000000")
    assert a.twofa_status()["second_facteur_bloque"]
    assert mod["main"](["--debloquer-2fa"], s) == 0
    assert not a.twofa_status()["second_facteur_bloque"]


def test_set_password_atomic_and_never_world_readable(tmp_path, monkeypatch):
    import os as _os
    seen: list[int] = []
    real_replace = _os.replace

    def spy(src, dst):
        seen.append(_os.stat(src).st_mode & 0o777)
        return real_replace(src, dst)
    monkeypatch.setattr(_os, "replace", spy)
    monkeypatch.setattr(_os, "umask", _os.umask)
    old = _os.umask(0o022)
    try:
        _run_set_password(monkeypatch, tmp_path / "owner_password_hash",
                          [PW, PW, "phrase-de-signature-longue", "phrase-de-signature-longue"], typed_user="proprio")
    finally:
        _os.umask(old)
    assert seen == [0o600, 0o600]  # empreinte et clé du moteur : 600 dès la création
    for n in ("owner_password_hash", "owner_command_key"):
        assert oct((tmp_path / n).stat().st_mode)[-3:] == "600"
    assert not list(tmp_path.glob(".*.tmp"))


def test_echec_de_reauthentification_ne_deconnecte_pas(client):
    """Correctif PATCH 14 final : un mot de passe erroné lors d'une ré-authentification renvoie 403 (refus) et non 401
    (session expirée) ; la session reste valide, la sécurité est inchangée (action refusée, tentative auditée)."""
    h = {"X-CSRF-Token": _login(client).json()["csrf"]}
    r = client.post("/api/compte/2fa/debut", json={"password": "faux-mot-de-passe-123"}, headers=h)
    assert r.status_code == 403 and "session conservée" in r.json()["error"]
    assert client.get("/api/status").status_code == 200

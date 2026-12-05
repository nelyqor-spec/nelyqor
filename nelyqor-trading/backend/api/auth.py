"""Authentification du propriétaire : identifiant + mot de passe scrypt, double authentification (TOTP + codes de
récupération), sessions serveur par appareil, cookie HttpOnly/Secure/SameSite=Strict, jeton CSRF (en-tête
X-CSRF-Token), limitation des tentatives par IP et globale.

Phase 8 :
- identifiant du propriétaire : 2e ligne facultative `identifiant=…` du secret `owner_password_hash` (aucun secret
  Docker nouveau, donc aucune installation existante cassée ; absente = identifiant non vérifié, comme avant) ;
- double authentification : une fois activée, la connexion ET la ré-authentification (activation du réel,
  liquidation) exigent un code TOTP à 6 chiffres ou un code de récupération à usage unique. Un code manquant ou faux
  est compté comme un échec, avec le même message qu'un mauvais mot de passe (aucune information pour un attaquant) ;
- sessions persistantes par appareil dans `api.db` (`store`) : elles survivent au redémarrage de l'API, se listent et
  se révoquent une à une ; changer le mot de passe ou la double authentification ferme les autres sessions.
Sans `store` (tests, compatibilité), tout reste en mémoire comme avant."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import threading
import time
from dataclasses import dataclass, field
from typing import Any

from . import totp

SCRYPT_N, SCRYPT_R, SCRYPT_P = 2 ** 14, 8, 1


def hash_password(pw: str, salt: bytes | None = None) -> str:
    if len(pw) < 12:
        raise ValueError("mot de passe trop court (12 caractères minimum)")
    salt = salt or secrets.token_bytes(16)
    dk = hashlib.scrypt(pw.encode(), salt=salt, n=SCRYPT_N, r=SCRYPT_R, p=SCRYPT_P, dklen=32)
    return f"scrypt${SCRYPT_N}${SCRYPT_R}${SCRYPT_P}${base64.b64encode(salt).decode()}${base64.b64encode(dk).decode()}"


def verify_password(pw: str, stored: str) -> bool:
    try:
        _, n, r, p, salt_b64, dk_b64 = stored.split("$")
        dk = hashlib.scrypt(pw.encode(), salt=base64.b64decode(salt_b64), n=int(n), r=int(r), p=int(p), dklen=32)
        return hmac.compare_digest(dk, base64.b64decode(dk_b64))
    except (ValueError, TypeError):
        return False


USER_PREFIX = "identifiant="


def parse_owner_secret(raw: str | None) -> tuple[str | None, str | None]:
    """Contenu du secret `owner_password_hash` -> (empreinte scrypt, identifiant ou None)."""
    pw_hash = user = None
    for line in (raw or "").splitlines():
        line = line.strip()
        if line.startswith("scrypt$"):
            pw_hash = line
        elif line.startswith(USER_PREFIX):
            user = line[len(USER_PREFIX):].strip() or None
    return pw_hash, user


def valid_username(u: str) -> bool:
    return 3 <= len(u) <= 64 and all(ch.isalnum() or ch in "._-@" for ch in u)


def _h(sid: str) -> str:
    return hashlib.sha256(sid.encode()).hexdigest()


def _pw_fp(password_hash: str | None) -> str:
    return hashlib.sha256((password_hash or "").encode()).hexdigest()[:16]


def device_label(user_agent: str) -> str:
    """Nom lisible de l'appareil (affiché dans la liste des appareils ; jamais utilisé pour décider)."""
    ua = user_agent or ""
    kind = next((k for k, v in (("iPhone", "iPhone"), ("iPad", "iPad"), ("Android", "Android"), ("Mac", "Macintosh"),
                                 ("Windows", "Windows"), ("Linux", "Linux")) if v in ua), "Appareil")
    nav = next((k for k, v in (("Edge", "Edg/"), ("Firefox", "Firefox"), ("Chrome", "Chrome"), ("Chrome", "CriOS"),
                                ("Safari", "Safari")) if v in ua), "navigateur")
    return f"{kind} · {nav}"


@dataclass
class Session:
    sid: str
    csrf: str
    created: float
    last_seen: float
    ip: str
    device: str = ""


PENDING_2FA_S = 900  # une activation commencée doit être confirmée dans les 15 min
MAX_2FA_FAILS_24H = 10  # échecs du second facteur (mot de passe juste) avant blocage, sur 24 h glissantes
MAX_CONFIRM_FAILS = 5  # codes faux à l'activation avant abandon du secret en attente
_DUMMY_SECRET = totp.new_secret()


@dataclass
class AuthManager:
    password_hash: str | None
    username: str | None = None
    ttl_s: int = 12 * 3600
    idle_s: int = 2 * 3600
    max_attempts_ip: int = 5
    # global élevé : un attaquant ne doit pas pouvoir verrouiller durablement le propriétaire
    # (l'arrêt d'urgence reste aussi possible en SSH : scripts/emergency_stop.sh)
    max_attempts_global: int = 200
    window_s: int = 900
    store: Any = None  # Database (api.db) : sessions et double authentification persistantes
    sessions: dict[str, Session] = field(default_factory=dict)
    attempts: dict[str, list[float]] = field(default_factory=dict)
    _mem_2fa: dict[str, Any] = field(default_factory=dict)
    _lock: threading.Lock = field(default_factory=threading.Lock)  # vérification + consommation atomiques
    _confirm_fails: int = 0

    # ------------------------------------------------------------ tentatives
    def _recent(self, key: str, now: float) -> list[float]:
        lst = [t for t in self.attempts.get(key, []) if now - t < self.window_s]
        self.attempts[key] = lst
        return lst

    def locked(self, ip: str, now: float | None = None) -> bool:
        now = now or time.time()
        return len(self._recent(ip, now)) >= self.max_attempts_ip or len(self._recent("*", now)) >= self.max_attempts_global

    def _fail(self, ip: str, now: float) -> None:
        self.attempts.setdefault(ip, []).append(now)
        self.attempts.setdefault("*", []).append(now)

    def _user_ok(self, username: str | None) -> bool:
        if not self.username:
            return True  # identifiant non configuré (installation antérieure) : mot de passe seul
        return hmac.compare_digest((username or "").strip().lower().encode(), self.username.strip().lower().encode())

    # ------------------------------------------------------------ double authentification
    def _2fa(self) -> dict[str, Any]:
        if self.store is None:
            return self._mem_2fa
        r = self.store.one("SELECT * FROM owner_2fa WHERE id=1")
        return dict(r) if r else {}

    def _save_2fa(self, **kw: Any) -> None:
        kw["updated"] = int(time.time())
        if self.store is None:
            self._mem_2fa.update(kw)
            return
        cur = self._2fa()
        cur.update(kw)
        cols = ["secret", "pending_secret", "pending_ts", "enabled", "last_step", "recovery", "updated", "echecs"]
        self.store.exec(f"INSERT OR REPLACE INTO owner_2fa(id,{','.join(cols)}) VALUES(1,{','.join('?' * len(cols))})",
                        tuple(cur.get(c) for c in cols))

    def twofa_enabled(self) -> bool:
        return bool(self._2fa().get("enabled"))

    def twofa_status(self) -> dict[str, Any]:
        st = self._2fa()
        rec = json.loads(st.get("recovery") or "[]")
        fails = self._recent_2fa_fails(time.time())
        return {"active": bool(st.get("enabled")), "codes_recuperation_restants": len(rec),
                "identifiant_configure": bool(self.username), "echecs_second_facteur_24h": len(fails),
                "second_facteur_bloque": len(fails) >= MAX_2FA_FAILS_24H}

    def _recent_2fa_fails(self, now: float) -> list[float]:
        return [t for t in json.loads(self._2fa().get("echecs") or "[]") if now - t < 86_400]

    def unblock_2fa(self) -> None:
        self._save_2fa(echecs="[]")

    def _dummy_second_factor(self, code: str | None) -> None:
        """Mot de passe faux : même travail qu'une vraie vérification (pas d'oracle temporel), sans rien consommer."""
        self._2fa()
        totp.verify(_DUMMY_SECRET, "".join(ch for ch in (code or "") if ch.isdigit())[:6].ljust(6, "0"))

    def _check_second_factor(self, code: str | None, now: float) -> bool:
        """Vrai si la double authentification est inactive, ou si `code` est un TOTP valide (anti-rejeu) ou un code
        de récupération non encore utilisé (il est alors consommé). Vérification et consommation sont ATOMIQUES
        (verrou + mise à jour conditionnelle en base) : deux requêtes simultanées ne peuvent pas utiliser le même
        code. Après MAX_2FA_FAILS_24H échecs en 24 h, tout code est refusé (force brute distribuée)."""
        with self._lock:
            st = self._2fa()
            if not st.get("enabled"):
                return True
            fails = self._recent_2fa_fails(now)
            ok = len(fails) < MAX_2FA_FAILS_24H and self._consume(st, (code or "").strip(), now)
            if not ok:
                self._save_2fa(echecs=json.dumps((fails + [now])[-50:]))
            return ok

    def _consume(self, st: dict[str, Any], code: str, now: float) -> bool:
        if not code:
            return False
        digits = "".join(ch for ch in code if ch.isdigit())
        if len(digits) == totp.DIGITS and len(code.replace(" ", "")) == totp.DIGITS:
            step = totp.verify(st["secret"], digits, now=now, last_step=st.get("last_step"))
            if step is None:
                return False
            if self.store is None:
                self._mem_2fa["last_step"] = step
                return True
            with self.store.tx() as c:  # conditionnelle : un autre processus a pu consommer ce pas entre-temps
                cur = c.execute("UPDATE owner_2fa SET last_step=?, updated=? WHERE id=1 AND enabled=1"
                                " AND (last_step IS NULL OR last_step<?)", (step, int(now), step))
                return cur.rowcount == 1
        if self.store is None:
            rec = json.loads(st.get("recovery") or "[]")
            hit = totp.match_recovery(code, rec)
            if hit is None:
                return False
            rec.remove(hit)
            self._mem_2fa["recovery"] = json.dumps(rec)
            return True
        with self.store.tx() as c:  # relecture DANS la transaction (BEGIN IMMEDIATE) puis consommation
            row = c.execute("SELECT recovery FROM owner_2fa WHERE id=1").fetchone()
            rec = json.loads((row[0] if row else None) or "[]")
            hit = totp.match_recovery(code, rec)
            if hit is None:
                return False
            rec.remove(hit)
            c.execute("UPDATE owner_2fa SET recovery=?, updated=? WHERE id=1", (json.dumps(rec), int(now)))
            return True

    def begin_2fa(self) -> dict[str, str]:
        """Étape 1 de l'activation : nouveau secret EN ATTENTE (l'ancien, s'il existe, reste en vigueur)."""
        sec = totp.new_secret()
        self._confirm_fails = 0
        self._save_2fa(pending_secret=sec, pending_ts=int(time.time()))
        return {"secret": sec, "uri": totp.provisioning_uri(sec, self.username or "proprietaire")}

    def confirm_2fa(self, code: str, keep_sid: str | None = None) -> list[str] | None:
        """Étape 2 : le code de l'application prouve que le secret est bien enregistré. Renvoie les codes de
        récupération (affichés UNE fois), ferme les autres sessions."""
        st = self._2fa()
        sec, ts = st.get("pending_secret"), st.get("pending_ts") or 0
        if not sec or time.time() - ts > PENDING_2FA_S:
            return None
        step = totp.verify(sec, code)
        if step is None:
            self._confirm_fails += 1
            if self._confirm_fails >= MAX_CONFIRM_FAILS:  # trop d'essais : secret en attente abandonné
                self._save_2fa(pending_secret=None, pending_ts=None)
            return None
        codes = totp.new_recovery_codes()
        self._save_2fa(secret=sec, pending_secret=None, pending_ts=None, enabled=1, last_step=step,
                       recovery=json.dumps([totp.hash_recovery(c) for c in codes]))
        self.revoke_others(keep_sid)
        return codes

    def new_recovery_codes(self) -> list[str]:
        codes = totp.new_recovery_codes()
        self._save_2fa(recovery=json.dumps([totp.hash_recovery(c) for c in codes]))
        return codes

    def disable_2fa(self, keep_sid: str | None = None) -> None:
        self._save_2fa(secret=None, pending_secret=None, pending_ts=None, enabled=0, last_step=None, recovery="[]")
        self.revoke_others(keep_sid)

    # ------------------------------------------------------------ connexion
    def login(self, pw: str, ip: str, username: str | None = None, code: str | None = None,
              device: str = "") -> Session | None:
        now = time.time()
        if self.locked(ip, now):
            return None
        ok = bool(self.password_hash) and verify_password(pw, self.password_hash or "")
        ok = self._user_ok(username) and ok
        if not ok:
            self._dummy_second_factor(code)
        if not ok or not self._check_second_factor(code, now):
            self._fail(ip, now)
            return None
        self.attempts.pop(ip, None)
        s = Session(secrets.token_urlsafe(32), secrets.token_urlsafe(32), now, now, ip, device[:80])
        self.sessions[s.sid] = s
        if self.store is not None:
            self.store.exec("INSERT INTO owner_sessions(sid_hash,csrf,created,last_seen,ip,device,pw_fp,revoked)"
                            " VALUES(?,?,?,?,?,?,?,0)",
                            (_h(s.sid), s.csrf, int(now), int(now), ip, s.device, _pw_fp(self.password_hash)))
        return s

    def verify_reauth(self, pw: str, ip: str, code: str | None = None) -> bool:
        """Ré-authentification pour les actions sensibles (activation réel, liquidation, double authentification)."""
        return self.reauth_reason(pw, ip, code) is None

    def reauth_reason(self, pw: str, ip: str, code: str | None = None) -> str | None:
        """PATCH 14.2 — comme `verify_reauth`, avec la cause PRÉCISE du refus, sans nouvel oracle : un mot de passe
        faux et un code faux restent indiscernables. Les seules causes distinguées ne dépendent pas du mot de passe
        (verrouillage, second facteur bloqué, code absent) ou exigent un code VALIDE déjà utilisé (rejeu), qu'un
        attaquant sans le téléphone n'a pas. Aucun secret n'est journalisé."""
        now = time.time()
        if self.locked(ip, now):
            return "trop de tentatives : réessayez dans 15 minutes"
        st = self._2fa()
        if st.get("enabled") and len(self._recent_2fa_fails(now)) >= MAX_2FA_FAILS_24H:
            return ("double authentification bloquée après trop de codes faux (24 h) : déblocage sur le serveur "
                    "(scripts/compte_admin.py --debloquer-2fa)")
        if st.get("enabled") and not (code or "").strip():
            return "code à 6 chiffres requis (double authentification active)"
        ok = bool(self.password_hash) and verify_password(pw, self.password_hash or "")
        if not ok:
            self._dummy_second_factor(code)
            self._fail(ip, now)
            return "mot de passe ou code incorrect"
        if self._check_second_factor(code, now):
            return None
        self._fail(ip, now)
        digits = "".join(ch for ch in (code or "") if ch.isdigit())
        sec = st.get("secret")
        if st.get("enabled") and sec and len(digits) == totp.DIGITS and totp.verify(sec, digits, now=now) is not None:
            return "ce code à 6 chiffres a déjà servi (connexion récente ?) : attendez le code suivant (30 s au plus)"
        return "mot de passe ou code incorrect (vérifiez aussi que l'heure de l'iPhone est automatique)"

    def get(self, sid: str | None) -> Session | None:
        if not sid:
            return None
        now = time.time()
        if self.store is not None:
            r = self.store.one("SELECT * FROM owner_sessions WHERE sid_hash=?", (_h(sid),))
            if (r is None or r["revoked"] or now - r["created"] > self.ttl_s or now - r["last_seen"] > self.idle_s
                    or not hmac.compare_digest(r["pw_fp"] or "", _pw_fp(self.password_hash))):
                self.sessions.pop(sid, None)
                return None
            if now - r["last_seen"] >= 60:  # écriture au plus une fois par minute et par appareil
                self.store.exec("UPDATE owner_sessions SET last_seen=? WHERE sid_hash=?", (int(now), _h(sid)))
            ps = Session(sid, r["csrf"], r["created"], now, r["ip"], r["device"] or "")
            self.sessions[sid] = ps
            return ps
        s = self.sessions.get(sid)
        if s is None or now - s.created > self.ttl_s or now - s.last_seen > self.idle_s:
            self.sessions.pop(sid or "", None)
            return None
        s.last_seen = now
        return s

    def logout(self, sid: str | None) -> None:
        self.sessions.pop(sid or "", None)
        if self.store is not None and sid:
            self.store.exec("DELETE FROM owner_sessions WHERE sid_hash=?", (_h(sid),))

    # ------------------------------------------------------------ appareils
    def devices(self, current_sid: str | None = None) -> list[dict[str, Any]]:
        now = time.time()
        cur = _h(current_sid) if current_sid else ""
        rows: list[dict[str, Any]]
        if self.store is None:
            rows = [{"sid_hash": _h(s.sid), "created": s.created, "last_seen": s.last_seen, "ip": s.ip,
                     "device": s.device} for s in self.sessions.values()]
        else:
            self.purge()
            rows = [dict(r) for r in self.store.q("SELECT * FROM owner_sessions WHERE revoked=0 ORDER BY last_seen DESC")]
        return [{"id": r["sid_hash"][:16], "appareil": r["device"] or "Appareil", "ip": r["ip"],
                 "ouverte_ms": int(r["created"] * 1000), "vue_ms": int(r["last_seen"] * 1000),
                 "expire_ms": int(min(r["created"] + self.ttl_s, r["last_seen"] + self.idle_s) * 1000),
                 "actuelle": r["sid_hash"] == cur} for r in rows
                if now - r["created"] <= self.ttl_s and now - r["last_seen"] <= self.idle_s]

    def revoke(self, device_id: str) -> bool:
        device_id = "".join(ch for ch in device_id if ch in "0123456789abcdef")[:16]
        if len(device_id) != 16:
            return False
        hit = False
        for sid in list(self.sessions):
            if _h(sid).startswith(device_id):
                self.sessions.pop(sid)
                hit = True
        if self.store is not None:
            n = len(self.store.q("SELECT 1 FROM owner_sessions WHERE substr(sid_hash,1,16)=? AND revoked=0", (device_id,)))
            self.store.exec("DELETE FROM owner_sessions WHERE substr(sid_hash,1,16)=?", (device_id,))
            hit = hit or n > 0
        return hit

    def revoke_others(self, keep_sid: str | None) -> int:
        keep = _h(keep_sid) if keep_sid else ""
        n = 0
        for sid in list(self.sessions):
            if _h(sid) != keep:
                self.sessions.pop(sid)
                n += 1
        if self.store is not None:
            n = len(self.store.q("SELECT 1 FROM owner_sessions WHERE sid_hash<>?", (keep,)))
            self.store.exec("DELETE FROM owner_sessions WHERE sid_hash<>?", (keep,))
        return n

    def purge(self) -> None:
        """Efface les sessions expirées (appelé à la liste des appareils et au démarrage)."""
        if self.store is None:
            return
        now = int(time.time())
        self.store.exec("DELETE FROM owner_sessions WHERE revoked=1 OR created<? OR last_seen<?",
                        (now - self.ttl_s, now - self.idle_s))

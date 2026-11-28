"""Double authentification du propriétaire (phase 8) : TOTP (RFC 6238) et codes de récupération.

- TOTP : HMAC-SHA1, 6 chiffres, pas de 30 s, tolérance d'un pas avant / après (décalage d'horloge du téléphone).
  Compatible avec les applications d'authentification courantes (Apple Mots de passe, Google Authenticator, 2FAS,
  Aegis…). Bibliothèque standard uniquement : aucune dépendance nouvelle.
- Anti-rejeu : un code déjà accepté (même pas de temps) est refusé ; le dernier pas accepté est mémorisé par
  l'appelant (base de l'API).
- Codes de récupération : 10 codes aléatoires de 10 caractères, affichés UNE seule fois, stockés uniquement sous
  forme d'empreinte (sha256 avec sel). Chaque code ne sert qu'une fois.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import struct
import time
from urllib.parse import quote

STEP_S = 30
DIGITS = 6
ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # sans 0/O/1/I : lisible et dictable


def new_secret() -> str:
    """Secret TOTP de 160 bits, en base32 (format attendu par les applications)."""
    return base64.b32encode(secrets.token_bytes(20)).decode().rstrip("=")


def _key(secret_b32: str) -> bytes:
    s = secret_b32.strip().replace(" ", "").upper()
    return base64.b32decode(s + "=" * (-len(s) % 8))


def code_at(secret_b32: str, step: int) -> str:
    mac = hmac.new(_key(secret_b32), struct.pack(">Q", step), hashlib.sha1).digest()
    off = mac[-1] & 0x0F
    val = (struct.unpack(">I", mac[off:off + 4])[0] & 0x7FFFFFFF) % (10 ** DIGITS)
    return str(val).zfill(DIGITS)


def verify(secret_b32: str, code: str, now: float | None = None, last_step: int | None = None,
           window: int = 1) -> int | None:
    """Pas de temps accepté (à mémoriser pour l'anti-rejeu), ou None. Refuse un pas ≤ `last_step`."""
    code = "".join(ch for ch in str(code) if ch.isdigit())
    if len(code) != DIGITS:
        return None
    step = int((time.time() if now is None else now) // STEP_S)
    for s in range(step - window, step + window + 1):
        if last_step is not None and s <= last_step:
            continue
        if hmac.compare_digest(code_at(secret_b32, s), code):
            return s
    return None


def provisioning_uri(secret_b32: str, account: str, issuer: str = "Nelyqor") -> str:
    """URI otpauth:// (à transformer en QR code, ou à saisir à la main dans l'application)."""
    return (f"otpauth://totp/{quote(issuer)}:{quote(account)}?secret={secret_b32}&issuer={quote(issuer)}"
            f"&algorithm=SHA1&digits={DIGITS}&period={STEP_S}")


def new_recovery_codes(n: int = 10) -> list[str]:
    return ["".join(secrets.choice(ALPHABET) for _ in range(10)) for _ in range(n)]


def normalize_recovery(code: str) -> str:
    return "".join(ch for ch in code.upper() if ch.isalnum())


def hash_recovery(code: str, salt: str | None = None) -> str:
    salt = salt or secrets.token_hex(8)
    return f"{salt}${hashlib.sha256((salt + normalize_recovery(code)).encode()).hexdigest()}"


def match_recovery(code: str, hashes: list[str]) -> str | None:
    """Empreinte correspondant au code (pour la marquer utilisée), ou None."""
    for h in hashes:
        salt, _, digest = h.partition("$")
        cand = hashlib.sha256((salt + normalize_recovery(code)).encode()).hexdigest()
        if hmac.compare_digest(cand, digest):
            return h
    return None

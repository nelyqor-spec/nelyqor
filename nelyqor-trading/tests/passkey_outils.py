"""PATCH 14.2 — authentificateur LOGICIEL pour les tests (même format que Face ID / iCloud Keychain : ES256,
attestation « none »). Aucun iPhone n'est simulé au-delà du protocole WebAuthn lui-même."""
from __future__ import annotations

import hashlib
import json
import os
from typing import Any

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec

from backend.core.command_sig import sign
from backend.core.passkey import ENROLL, b64u, champs_inscription, defi

RP = "nelyqor.test"
ORIGINE = "https://nelyqor.test"


def cbor(v: Any) -> bytes:
    def tete(maj: int, n: int) -> bytes:
        if n < 24:
            return bytes([maj << 5 | n])
        for ai, ln in ((24, 1), (25, 2), (26, 4), (27, 8)):
            if n < 1 << (8 * ln):
                return bytes([maj << 5 | ai]) + n.to_bytes(ln, "big")
        raise ValueError
    if isinstance(v, bool) or v is None:
        return bytes([0xF5 if v is True else 0xF4 if v is False else 0xF6])
    if isinstance(v, int):
        return tete(0, v) if v >= 0 else tete(1, -1 - v)
    if isinstance(v, bytes):
        return tete(2, len(v)) + v
    if isinstance(v, str):
        b = v.encode()
        return tete(3, len(b)) + b
    if isinstance(v, list):
        return tete(4, len(v)) + b"".join(cbor(x) for x in v)
    if isinstance(v, dict):
        return tete(5, len(v)) + b"".join(cbor(k) + cbor(x) for k, x in v.items())
    raise TypeError(type(v))


class Authentificateur:
    def __init__(self, rp: str = RP, compteur: bool = False) -> None:
        self.k = ec.generate_private_key(ec.SECP256R1())
        self.cid = os.urandom(16)
        self.rp = rp
        self.count = 0
        self.compteur = compteur

    @property
    def id(self) -> str:
        return b64u(self.cid)

    @property
    def raw(self) -> bytes:
        return self.k.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)

    def entree(self, cle_hmac: bytes, nom: str = "iPhone", ts: int = 1_770_000_000_000, nonce: str = "ins-1") -> dict[str, Any]:
        f = champs_inscription(self.id, b64u(self.raw), nom, self.rp)
        return {"id": self.id, "cle_publique": b64u(self.raw), "nom": nom, "cree_ms": ts, "revoquee_ms": None,
                "sign_count": 0, "inscription": {"signature": sign(cle_hmac, ENROLL, ts, nonce, f), "sig_ts": ts,
                                                 "sig_nonce": nonce, "sig_fields": f}}

    def _ad(self, flags: int, rp: str | None, extra: bytes = b"") -> bytes:
        if self.compteur:
            self.count += 1
        return hashlib.sha256((rp or self.rp).encode()).digest() + bytes([flags]) + self.count.to_bytes(4, "big") + extra

    def assertion(self, autorisation: dict[str, Any], origine: str = ORIGINE, rp: str | None = None, flags: int = 0x05,
                  typ: str = "webauthn.get", challenge: bytes | None = None, cle: Any = None) -> dict[str, Any]:
        cdj = json.dumps({"type": typ, "challenge": b64u(challenge if challenge is not None else defi(autorisation)),
                          "origin": origine, "crossOrigin": False}).encode()
        ad = self._ad(flags, rp)
        sig = (cle or self.k).sign(ad + hashlib.sha256(cdj).digest(), ec.ECDSA(hashes.SHA256()))
        return {"id": self.id, "rawId": self.id, "type": "public-key", "clientExtensionResults": {},
                "response": {"clientDataJSON": b64u(cdj), "authenticatorData": b64u(ad), "signature": b64u(sig),
                             "userHandle": None}}

    def inscription(self, challenge: bytes, origine: str = ORIGINE) -> dict[str, Any]:
        n = self.k.public_key().public_numbers()
        cose = cbor({1: 2, 3: -7, -1: 1, -2: n.x.to_bytes(32, "big"), -3: n.y.to_bytes(32, "big")})
        ad = self._ad(0x45, None, bytes(16) + len(self.cid).to_bytes(2, "big") + self.cid + cose)
        cdj = json.dumps({"type": "webauthn.create", "challenge": b64u(challenge), "origin": origine,
                          "crossOrigin": False}).encode()
        ao = cbor({"fmt": "none", "attStmt": {}, "authData": ad})
        return {"id": self.id, "rawId": self.id, "type": "public-key", "clientExtensionResults": {},
                "authenticatorAttachment": "platform",
                "response": {"clientDataJSON": b64u(cdj), "attestationObject": b64u(ao), "transports": ["internal"]}}


def autorisation(action: str, defi_api: str = "d" * 43, ts: int = 1_770_000_000_000, nonce: str = "nonce-0001",
                 rp: str = RP, **champs: Any) -> dict[str, Any]:
    return {"action": action, **champs, "ts": ts, "nonce": nonce, "defi": defi_api, "rp_id": rp}

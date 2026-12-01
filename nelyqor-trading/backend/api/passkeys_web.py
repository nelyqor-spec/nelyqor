"""PATCH 14.2 — côté API des clés d'accès (bibliothèque WebAuthn reconnue : py_webauthn, Duo Labs).

L'API est une PREMIÈRE barrière seulement : elle délivre des défis à usage unique, vérifie inscription et assertions
avec py_webauthn (origine HTTPS exacte, RP ID, userVerification « required »), puis relaie au moteur. Le moteur et
l'agent de mise à jour revérifient TOUT indépendamment (backend/core/passkey.py) avec la clé du propriétaire que
l'API ne possède pas : une API compromise ne peut fabriquer ni inscription ni autorisation.
"""
from __future__ import annotations

import os
import secrets
import threading
import time
from typing import Any

from ..core.passkey import b64u, defi, unb64u

TTL_S = 300
OWNER_ID = b"nelyqor-proprietaire"   # un seul utilisateur : le propriétaire


def config() -> tuple[str, str]:
    dom = (os.environ.get("NELYQOR_DOMAIN") or "").strip().lower()
    return dom, (os.environ.get("NELYQOR_PASSKEY_ORIGIN") or (f"https://{dom}" if dom else "")).strip()


def cose_es256(raw65: bytes) -> bytes:
    """Clé COSE (EC2, P-256, ES256) à partir du point non compressé : forme attendue par py_webauthn."""
    import cbor2
    return bytes(cbor2.dumps({1: 2, 3: -7, -1: 1, -2: raw65[1:33], -3: raw65[33:65]}))


def raw_de_cose(cose: bytes) -> bytes:
    import cbor2
    m = cbor2.loads(cose)
    if m.get(1) != 2 or m.get(3) != -7 or m.get(-1) != 1:
        raise ValueError("seules les clés ES256 (P-256) sont acceptées")
    return b"\x04" + bytes(m[-2]) + bytes(m[-3])


class PasskeysWeb:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._inscriptions: dict[str, tuple[float, bytes, str]] = {}   # jeton -> (instant, défi, session)
        self._defis: dict[str, float] = {}                              # défi délivré -> instant

    def _purge(self, now: float) -> None:
        self._inscriptions = {k: v for k, v in self._inscriptions.items() if now - v[0] < TTL_S}
        self._defis = {k: v for k, v in self._defis.items() if now - v < TTL_S}

    # ------------------------------------------------------------ inscription
    def options_inscription(self, sid: str, existantes: list[str]) -> dict[str, Any]:
        import json

        from webauthn import generate_registration_options, options_to_json
        from webauthn.helpers.cose import COSEAlgorithmIdentifier
        from webauthn.helpers.structs import (AttestationConveyancePreference, AuthenticatorSelectionCriteria,
                                              PublicKeyCredentialDescriptor, ResidentKeyRequirement,
                                              UserVerificationRequirement)
        rp, _ = config()
        if not rp:
            raise ValueError("domaine non configuré (NELYQOR_DOMAIN) : clés d'accès indisponibles")
        opts = generate_registration_options(
            rp_id=rp, rp_name="Nelyqor Trading", user_id=OWNER_ID, user_name="proprietaire",
            user_display_name="Propriétaire Nelyqor", attestation=AttestationConveyancePreference.NONE,
            authenticator_selection=AuthenticatorSelectionCriteria(resident_key=ResidentKeyRequirement.PREFERRED,
                                                                   user_verification=UserVerificationRequirement.REQUIRED),
            supported_pub_key_algs=[COSEAlgorithmIdentifier.ECDSA_SHA_256], timeout=120_000,
            exclude_credentials=[PublicKeyCredentialDescriptor(id=unb64u(x)) for x in existantes])
        jeton = secrets.token_urlsafe(24)
        with self._lock:
            now = time.time()
            self._purge(now)
            self._inscriptions[jeton] = (now, opts.challenge, sid)
        return {"jeton": jeton, "options": json.loads(options_to_json(opts))}

    def verifier_inscription(self, sid: str, jeton: str, credential: dict[str, Any], cle_publique: str) -> dict[str, str]:
        """Vérifie la réponse d'inscription ; la clé publique extraite par l'iPhone doit être celle vérifiée ici."""
        from webauthn import verify_registration_response
        with self._lock:
            self._purge(time.time())
            ins = self._inscriptions.pop(jeton, None)          # usage unique
        if ins is None or ins[2] != sid:
            raise ValueError("demande d'inscription expirée ou inconnue : recommencez")
        rp, origine = config()
        v = verify_registration_response(credential=credential, expected_challenge=ins[1], expected_origin=origine,
                                         expected_rp_id=rp, require_user_verification=True)
        raw = raw_de_cose(bytes(v.credential_public_key))
        cid = b64u(bytes(v.credential_id))
        if raw != unb64u(cle_publique) or cid != credential.get("id"):
            raise ValueError("la clé publique transmise ne correspond pas à la clé vérifiée : refus")
        return {"credential_id": cid, "cle_publique": b64u(raw)}

    # ------------------------------------------------------------ autorisations
    def nouveau_defi(self) -> str:
        d = secrets.token_urlsafe(32)
        with self._lock:
            now = time.time()
            self._purge(now)
            self._defis[d] = now
        return d

    def verifier_autorisation(self, registre: list[dict[str, Any]], autorisation: dict[str, Any],
                              assertion: dict[str, Any]) -> None:
        """Première barrière (l'API) : défi délivré ici et non encore utilisé, puis assertion vérifiée par py_webauthn.
        Lève ValueError avec la cause précise."""
        from webauthn import verify_authentication_response
        if not isinstance(autorisation, dict) or not isinstance(assertion, dict):
            raise ValueError("autorisation Face ID absente")
        with self._lock:
            self._purge(time.time())
            if self._defis.pop(str(autorisation.get("defi")), None) is None:   # consommé, même en cas d'échec
                raise ValueError("défi inconnu, expiré ou déjà utilisé : recommencez")
        e = next((x for x in registre if x.get("id") == assertion.get("id")), None)
        if e is None or e.get("revoquee_ms"):
            raise ValueError("clé d'accès inconnue ou révoquée")
        rp, origine = config()
        try:
            verify_authentication_response(credential=assertion, expected_challenge=defi(autorisation),
                                           expected_rp_id=rp, expected_origin=origine,
                                           credential_public_key=cose_es256(unb64u(str(e["cle_publique"]))),
                                           credential_current_sign_count=int(e.get("sign_count") or 0),
                                           require_user_verification=True)
        except Exception as ex:   # noqa: BLE001 — message de la bibliothèque (jamais de secret)
            raise ValueError(f"vérification Face ID refusée : {str(ex)[:160]}") from ex

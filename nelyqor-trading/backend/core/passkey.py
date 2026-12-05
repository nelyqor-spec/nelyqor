"""PATCH 14.2 — clés d'accès (passkeys, WebAuthn/FIDO2) du propriétaire, vérifiées INDÉPENDAMMENT par le moteur et
par l'agent de mise à jour de l'hôte (bibliothèque standard ; `cryptography` utilisée si elle est installée).

Modèle de confiance (aucun affaiblissement de la signature existante) :
- Une clé d'accès n'est reconnue que si son INSCRIPTION est signée par la phrase de signature du propriétaire
  (HMAC `passkey_enroll`, clé secrets/owner_command_key que l'API ne possède pas). La signature couvre l'empreinte
  SHA-256 de la clé publique extraite SUR L'IPHONE de la réponse de l'authentificateur : une API compromise ne peut
  ni inscrire sa propre clé, ni substituer une clé. Changer la phrase de signature invalide toutes les inscriptions.
- Chaque autorisation est un objet canonique {action, commit, ts, nonce, defi, rp_id, ...} dont le SHA-256 est le
  défi WebAuthn signé par l'authentificateur après Face ID (userVerification « required ») : l'autorisation est liée
  à l'action ET au commit exacts ; fenêtre de 5 min, nonce à usage unique, refus après une révocation.
- Vérifications : type « webauthn.get », défi, origine HTTPS exacte, empreinte du RP ID, indicateurs « présence » et
  « vérification de l'utilisateur », signature ECDSA P-256 (ES256) sur authenticatorData ‖ SHA-256(clientDataJSON),
  compteur de signatures (s'il est utilisé par l'authentificateur).
Aucune donnée biométrique n'existe côté serveur : Face ID déverrouille la clé privée DANS l'iPhone.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
from typing import Any

from .command_sig import FUTURE_TOLERANCE_MS, VALIDITY_MS, sign

ENROLL = "passkey_enroll"
MAX_CLES = 10
ACTIONS_MAJ = {"installer", "revenir"}


def _d(v: Any) -> dict[str, Any]:
    return v if isinstance(v, dict) else {}


def b64u(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def unb64u(s: str) -> bytes:
    if not isinstance(s, str) or len(s) > 8192:
        raise ValueError("base64url invalide")
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def canonical(v: Any) -> bytes:
    """Identique à `canonical` de frontend/sig.js (clés triées, sans espaces, UTF-8)."""
    return json.dumps(v, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def defi(autorisation: dict[str, Any]) -> bytes:
    """Défi WebAuthn = SHA-256 de l'autorisation canonique (liaison exacte action + commit + nonce + horodatage)."""
    return hashlib.sha256(canonical(autorisation)).digest()


# ------------------------------------------------------------------ ECDSA P-256 (vérification seulement)
_P = 0xFFFFFFFF00000001000000000000000000000000FFFFFFFFFFFFFFFFFFFFFFFF
_A = _P - 3
_B = 0x5AC635D8AA3A93E7B3EBBD55769886BC651D06B0CC53B0F63BCE3C3E27D2604B
_N = 0xFFFFFFFF00000000FFFFFFFFFFFFFFFFBCE6FAADA7179E84F3B9CAC2FC632551
_G = (0x6B17D1F2E12C4247F8BCE6E563A440F277037D812DEB33A0F4A13945D898C296,
      0x4FE342E2FE1A7F9B8EE7EB4A7C0F9E162BCE33576B315ECECBB6406837BF51F5)


def _add(p: tuple[int, int] | None, q: tuple[int, int] | None) -> tuple[int, int] | None:
    if p is None:
        return q
    if q is None:
        return p
    if p[0] == q[0] and (p[1] + q[1]) % _P == 0:
        return None
    if p == q:
        lam = (3 * p[0] * p[0] + _A) * pow(2 * p[1], -1, _P) % _P
    else:
        lam = (q[1] - p[1]) * pow(q[0] - p[0], -1, _P) % _P
    x = (lam * lam - p[0] - q[0]) % _P
    return x, (lam * (p[0] - x) - p[1]) % _P


def _mul(k: int, p: tuple[int, int]) -> tuple[int, int] | None:
    r: tuple[int, int] | None = None
    q: tuple[int, int] | None = p
    while k:
        if k & 1:
            r = _add(r, q)
        q = _add(q, q)
        k >>= 1
    return r


def _der_sig(sig: bytes) -> tuple[int, int]:
    """Signature ECDSA encodée DER : SEQUENCE { INTEGER r, INTEGER s } (forme stricte)."""
    if len(sig) < 8 or sig[0] != 0x30 or sig[1] != len(sig) - 2:
        raise ValueError("signature DER invalide")
    i, out = 2, []
    for _ in range(2):
        if sig[i] != 0x02:
            raise ValueError("signature DER invalide")
        n = sig[i + 1]
        v = sig[i + 2:i + 2 + n]
        if n == 0 or len(v) != n or (v[0] & 0x80) or (n > 1 and v[0] == 0 and not v[1] & 0x80):
            raise ValueError("signature DER invalide")
        out.append(int.from_bytes(v, "big"))
        i += 2 + n
    if i != len(sig):
        raise ValueError("signature DER invalide")
    return out[0], out[1]


def _verify_pur(pub65: bytes, sig: bytes, msg: bytes) -> bool:
    x, y = int.from_bytes(pub65[1:33], "big"), int.from_bytes(pub65[33:], "big")
    if not (x < _P and y < _P and (y * y - x * x * x - _A * x - _B) % _P == 0):
        return False                                   # point hors de la courbe : refus
    r, s = _der_sig(sig)
    if not (1 <= r < _N and 1 <= s < _N):
        return False
    e = int.from_bytes(hashlib.sha256(msg).digest(), "big")
    w = pow(s, -1, _N)
    pt = _add(_mul(e * w % _N, _G), _mul(r * w % _N, (x, y)))
    return pt is not None and pt[0] % _N == r


def verify_es256(pub65: bytes, sig: bytes, msg: bytes) -> bool:
    """Vrai si `sig` (DER) est une signature ES256 valide de `msg` par la clé publique non compressée `pub65`."""
    if len(pub65) != 65 or pub65[0] != 0x04:
        return False
    try:
        from cryptography.exceptions import InvalidSignature
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.asymmetric import ec
    except ImportError:   # hôte sans `cryptography` (agent) : vérification en Python pur, données publiques seulement
        try:
            return _verify_pur(pub65, sig, msg)
        except (ValueError, IndexError):
            return False
    try:
        ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), pub65).verify(sig, msg, ec.ECDSA(hashes.SHA256()))
        return True
    except (InvalidSignature, ValueError):
        return False


# ------------------------------------------------------------------ inscription (signée par la phrase du propriétaire)
def champs_inscription(credential_id: str, cle_publique: str, nom: str, rp_id: str) -> dict[str, Any]:
    return {"credential_id": credential_id, "cle_publique_sha256": hashlib.sha256(unb64u(cle_publique)).hexdigest(),
            "nom": nom, "rp_id": rp_id}


def verifier_inscription(cle_hmac: bytes | None, e: dict[str, Any], rp_id: str) -> str | None:
    """Contrôle PERMANENT d'une clé inscrite : signature HMAC du propriétaire (sans fenêtre de fraîcheur : c'est une
    déclaration durable), empreinte de la clé publique, identifiant et RP ID. None si valide, sinon la raison."""
    if cle_hmac is None:
        return "clé de vérification du propriétaire absente (secrets/owner_command_key)"
    ins = _d(e.get("inscription"))
    f = ins.get("sig_fields")
    if not (isinstance(f, dict) and isinstance(ins.get("signature"), str) and isinstance(ins.get("sig_ts"), int)
            and isinstance(ins.get("sig_nonce"), str)):
        return "inscription de la clé d'accès non signée par le propriétaire"
    try:
        attendu = champs_inscription(str(e.get("id")), str(e.get("cle_publique")), str(f.get("nom", "")), rp_id)
    except ValueError:
        return "clé publique illisible"
    if f != attendu:
        return "inscription de la clé d'accès incohérente (clé, identifiant ou domaine différents de ceux signés)"
    if not hmac.compare_digest(ins["signature"], sign(cle_hmac, ENROLL, ins["sig_ts"], ins["sig_nonce"], f)):
        return "inscription signée avec une autre phrase de signature (phrase changée depuis ?) : clé non reconnue"
    return None


# ------------------------------------------------------------------ autorisation (assertion WebAuthn)
def verifier_assertion(registre: list[dict[str, Any]], autorisation: Any, assertion: Any, *, cle_hmac: bytes | None,
                       rp_id: str, origine: str, now_ms: int, nonces_utilises: set[str], actions: set[str],
                       not_before_ms: int = 0, revoquees: set[str] | None = None) -> tuple[str | None, dict[str, Any] | None, int]:
    """(None, entrée, compteur) si l'autorisation est valide ; sinon (raison précise, entrée éventuelle, 0)."""
    if not rp_id or not origine.startswith(("https://", "http://localhost")):
        return "domaine des clés d'accès non configuré (NELYQOR_DOMAIN)", None, 0
    if not isinstance(autorisation, dict) or not isinstance(assertion, dict):
        return "autorisation Face ID absente", None, 0
    a = autorisation
    if a.get("action") not in actions:
        return f"action « {a.get('action')} » non autorisée pour cette commande", None, 0
    ts, nonce = a.get("ts"), a.get("nonce")
    if not (isinstance(ts, int) and isinstance(nonce, str) and 8 <= len(nonce) <= 64 and isinstance(a.get("defi"), str)):
        return "autorisation incomplète (horodatage, nonce ou défi)", None, 0
    if a.get("rp_id") != rp_id:
        return "autorisation émise pour un autre domaine", None, 0
    if ts > now_ms + FUTURE_TOLERANCE_MS:
        return "autorisation datée dans le futur (horloge de l'iPhone ?)", None, 0
    if now_ms - ts > VALIDITY_MS:
        return "autorisation expirée (plus de 5 minutes)", None, 0
    if ts <= not_before_ms:
        return "autorisation antérieure à une révocation (arrêt d'urgence ou retour en simulation)", None, 0
    if nonce in nonces_utilises:
        return "autorisation déjà utilisée (rejeu refusé)", None, 0
    cid = assertion.get("id")
    e = next((x for x in registre if isinstance(x, dict) and x.get("id") == cid), None)
    if e is None:
        return "clé d'accès inconnue de ce serveur", None, 0
    if e.get("revoquee_ms") or cid in (revoquees or set()):
        return "clé d'accès révoquée", e, 0
    why = verifier_inscription(cle_hmac, e, rp_id)
    if why is not None:
        return why, e, 0
    r = _d(assertion.get("response"))
    try:
        cdj, ad, sig = unb64u(r["clientDataJSON"]), unb64u(r["authenticatorData"]), unb64u(r["signature"])
        cd = json.loads(cdj)
        pub = unb64u(str(e["cle_publique"]))
    except (KeyError, ValueError, TypeError):
        return "réponse de l'authentificateur illisible", e, 0
    if not isinstance(cd, dict) or cd.get("type") != "webauthn.get":
        return "réponse de l'authentificateur d'un autre type", e, 0
    if cd.get("challenge") != b64u(defi(a)):
        return "le défi signé ne correspond pas à cette autorisation (action, version ou nonce modifiés)", e, 0
    if cd.get("origin") != origine:
        return f"origine refusée ({str(cd.get('origin'))[:80]})", e, 0
    if cd.get("crossOrigin") is True:
        return "autorisation émise depuis un cadre d'un autre site", e, 0
    if len(ad) < 37 or ad[:32] != hashlib.sha256(rp_id.encode()).digest():
        return "empreinte du domaine (RP ID) incorrecte", e, 0
    if not ad[32] & 0x01:
        return "présence de l'utilisateur non confirmée", e, 0
    if not ad[32] & 0x04:
        return "vérification de l'utilisateur (Face ID ou code de l'iPhone) absente", e, 0
    if not verify_es256(pub, sig, ad + hashlib.sha256(cdj).digest()):
        return "signature de la clé d'accès invalide", e, 0
    compteur, connu = int.from_bytes(ad[33:37], "big"), int(e.get("sign_count") or 0)
    if (compteur or connu) and compteur <= connu:
        return "compteur de la clé d'accès non croissant (clé clonée ?)", e, 0
    return None, e, compteur

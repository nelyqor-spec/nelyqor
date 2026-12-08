// PATCH 14.2 — clés d'accès (passkeys, WebAuthn) : Face ID sur l'iPhone, rien de biométrique ne quitte l'appareil.
// La clé publique est extraite ICI de la réponse de l'authentificateur (CBOR), puis son empreinte est signée par la
// phrase de signature : une API compromise ne peut pas substituer sa propre clé. Chaque autorisation est un objet
// canonique {action, commit, ts, nonce, defi, rp_id} dont le SHA-256 est le défi signé après Face ID.
import { canonical } from "./sig.js?v=20261208-28";

export const b64u = (buf) => btoa(String.fromCharCode(...new Uint8Array(buf))).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
export const unb64u = (s) => Uint8Array.from(atob(s.replace(/-/g, "+").replace(/_/g, "/") + "=".repeat((4 - (s.length % 4)) % 4)), (c) => c.charCodeAt(0));
export const disponible = () => typeof window !== "undefined" && !!window.PublicKeyCredential && !!navigator.credentials;
export async function faceIdDisponible() {
  try { return disponible() && await PublicKeyCredential.isUserVerifyingPlatformAuthenticatorAvailable(); } catch (_) { return false; }
}

// CBOR minimal (lecture) : entiers, chaînes d'octets / de texte, tableaux, tables — ce qu'utilisent attestationObject et COSE
export function cbor(bytes) {
  let i = 0;
  const u = (n) => { let v = 0; for (let k = 0; k < n; k++) v = v * 256 + bytes[i++]; return v; };
  const lire = () => {
    const ib = bytes[i++], maj = ib >> 5, ai = ib & 31;
    if (ai > 27) throw new Error("CBOR non pris en charge");
    const n = ai < 24 ? ai : u(1 << (ai - 24));
    if (maj === 0) return n;
    if (maj === 1) return -1 - n;
    if (maj === 2) { const b = bytes.slice(i, i + n); i += n; return b; }
    if (maj === 3) { const b = bytes.slice(i, i + n); i += n; return new TextDecoder().decode(b); }
    if (maj === 4) return Array.from({ length: n }, lire);
    if (maj === 5) { const m = new Map(); for (let k = 0; k < n; k++) { const key = lire(); m.set(key, lire()); } return m; }
    if (maj === 7 && ai >= 20 && ai <= 22) return [false, true, null][ai - 20];
    throw new Error("CBOR non pris en charge");
  };
  const v = lire();
  return { v, fin: i };
}
// clé publique (point non compressé 0x04‖x‖y) lue dans authenticatorData d'une inscription ; ES256 uniquement
export function clePublique(attestationObject) {
  const ao = cbor(new Uint8Array(attestationObject)).v, ad = ao.get("authData");
  if (!(ad instanceof Uint8Array) || !(ad[32] & 0x40)) throw new Error("réponse d'inscription sans clé");
  if (!(ad[32] & 0x04)) throw new Error("vérification de l'utilisateur (Face ID) absente");
  const L = ad[53] * 256 + ad[54], cid = ad.slice(55, 55 + L);
  const cose = cbor(ad.slice(55 + L)).v;
  if (cose.get(1) !== 2 || cose.get(3) !== -7 || cose.get(-1) !== 1) throw new Error("type de clé non pris en charge (ES256 attendu)");
  const x = cose.get(-2), y = cose.get(-3), raw = new Uint8Array(65);
  raw[0] = 4; raw.set(x, 1); raw.set(y, 33);
  return { credentialId: b64u(cid), cle: b64u(raw), raw };
}
export async function sha256hex(bytes) {
  return [...new Uint8Array(await crypto.subtle.digest("SHA-256", bytes))].map((b) => b.toString(16).padStart(2, "0")).join("");
}

const erreur = (e) => {
  const n = e && e.name;
  if (n === "NotAllowedError") return new Error("Face ID annulé ou refusé : aucune action n'a été effectuée");
  if (n === "InvalidStateError") return new Error("cette clé d'accès est déjà enregistrée sur cet appareil");
  if (n === "SecurityError") return new Error("domaine non autorisé pour les clés d'accès (ouvrez Nelyqor par son adresse HTTPS)");
  if (n === "AbortError") return new Error("opération Face ID interrompue");
  return new Error(`clé d'accès : ${(e && e.message) || e}`);
};

// Inscription : options délivrées par l'API (défi à usage unique) → Face ID → réponse + clé extraite localement
export async function creer(options) {
  const o = structuredClone(options);
  o.challenge = unb64u(o.challenge);
  o.user.id = unb64u(o.user.id);
  o.excludeCredentials = (o.excludeCredentials || []).map((c) => ({ ...c, id: unb64u(c.id) }));
  o.authenticatorSelection = { ...(o.authenticatorSelection || {}), userVerification: "required" };
  let c;
  try { c = await navigator.credentials.create({ publicKey: o }); } catch (e) { throw erreur(e); }
  const k = clePublique(c.response.attestationObject);
  if (k.credentialId !== b64u(c.rawId)) throw new Error("identifiant de clé incohérent");
  return {
    cle: k, credential: { id: c.id, rawId: b64u(c.rawId), type: c.type, clientExtensionResults: c.getClientExtensionResults ? c.getClientExtensionResults() : {},
      response: { clientDataJSON: b64u(c.response.clientDataJSON), attestationObject: b64u(c.response.attestationObject),
        transports: c.response.getTransports ? c.response.getTransports() : [] } },
  };
}

// Autorisation : l'objet canonique est construit ICI (action et commit exacts), son SHA-256 devient le défi WebAuthn
export async function autoriser(champs, d) {
  const autorisation = { ...champs, ts: Date.now(), nonce: crypto.randomUUID(), defi: d.defi, rp_id: d.rp_id };
  const challenge = new Uint8Array(await crypto.subtle.digest("SHA-256", new TextEncoder().encode(canonical(autorisation))));
  let c;
  try {
    c = await navigator.credentials.get({ publicKey: { challenge, rpId: d.rp_id, userVerification: "required", timeout: 120000,
      allowCredentials: (d.cles || []).map((id) => ({ type: "public-key", id: unb64u(id) })) } });
  } catch (e) { throw erreur(e); }
  return { autorisation, assertion: { id: c.id, rawId: b64u(c.rawId), type: c.type, clientExtensionResults: {},
    response: { clientDataJSON: b64u(c.response.clientDataJSON), authenticatorData: b64u(c.response.authenticatorData),
      signature: b64u(c.response.signature), userHandle: c.response.userHandle ? b64u(c.response.userHandle) : null } } };
}
